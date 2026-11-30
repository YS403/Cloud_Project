"use client";
// The live story page:
//   top     - AGENTS AT WORK: one small box per agent, live
//   left    - the STORY: committed passages only (how each was chosen: "how the agents chose this")
//   right   - CHAT with the agents (Claude-style), plus Cast / Log tabs
import { useEffect, useRef, useState } from "react";
import { api, useLive, useUser } from "../../lib";
import { AgentDesk, AuthorBadges, Badge, ProposalSwiper, ROLES, WithBadges, cardKey, reduceCard, useAgents } from "../../agents";
import Chat from "../../Chat";
import { ArrowLeft, Flag, Lock, Pause, Play } from "@phosphor-icons/react";

const byQueue = (ideas) => [...ideas].sort((a, b) => (b.steer ? 1 : 0) - (a.steer ? 1 : 0) || b.votes - a.votes || a.id - b.id);

export default function Story({ id, wsBase }) {
  const { user } = useUser();
  const [snap, setSnap] = useState(null); // { story, passages, ideas, log, cast, chat }
  const [viewers, setViewers] = useState(0);
  const [newest, setNewest] = useState(0);
  const [cards, setCards] = useState({}); // agent box key -> what that agent is doing
  const [tab, setTab] = useState("chat");
  const [error, setError] = useState("");
  const [confirmEnd, setConfirmEnd] = useState(false);
  const heartbeats = useAgents();
  const boxRef = useRef(null);
  const follow = useRef(true);

  async function resync() {
    setSnap(await api("GET", `/api/stories/${id}`));
  }

  // SNAPSHOT first, then live updates. A commit we already have is ignored; a gap means we
  // missed one, so we fetch the whole state again (consistency on top of fire-and-forget).
  const connected = useLive(`/ws/stories/${id}`, (m) => {
    if (m.type === "snapshot") return setSnap(m);
    if (m.type === "presence") return setViewers(m.viewers);
    if (m.type === "draft" || m.type === "activity") {
      return setCards((cs) => ({ ...cs, [cardKey(m)]: reduceCard(cs[cardKey(m)], m) }));
    }
    setSnap((s) => {
      if (!s) return s;
      switch (m.type) {
        case "commit": {
          const v = s.story.version;
          if (m.version <= v) return s;
          if (m.version > v + 1) { resync(); return s; }
          setNewest(m.version);
          return { ...s, story: { ...s.story, version: m.version, status: s.story.max_passages && m.version >= s.story.max_passages ? "finished" : s.story.status },
                   passages: [...s.passages, { version: m.version, text: m.text, agent_id: m.author, role: m.role,
                                               score: m.score, edited_by: m.edited_by, round_id: m.round }] };
        }
        case "log":       return { ...s, log: [...s.log, m].slice(-80) };
        case "status":    return { ...s, story: { ...s.story, status: m.status } };
        case "idea":      return s.ideas.some((i) => i.id === m.idea.id) ? s : { ...s, ideas: byQueue([...s.ideas, m.idea]) };
        case "idea_used": return { ...s, ideas: s.ideas.filter((i) => i.id !== m.idea_id) };
        case "cast":      return { ...s, cast: m.cast };
        case "awaiting":  return { ...s, awaiting: m.version };  // waiting for a reader after passage N (0 = not waiting)
        case "chat":      return s.chat.some((x) => x.id === m.message.id) ? s : { ...s, chat: [...s.chat, m.message].slice(-120) };
        default:          return s;
      }
    });
  }, wsBase);

  const count = snap?.passages.length ?? 0;
  useEffect(() => {
    const box = boxRef.current;
    if (box && follow.current) box.scrollTop = box.scrollHeight;
  }, [count]);

  async function act(fn) {
    try { await fn(); setError(""); } catch (e) { setError(e.message); }
  }

  if (!snap) return (<div className="skeleton-page" aria-busy="true" aria-label={connected ? "Loading the story" : "Connecting"}>
      <div className="sk sk-title" />
      <div className="sk-row">{Array.from({ length: 7 }, (_, i) => <div key={i} className="sk sk-box" />)}</div>
      <div className="sk-grid"><div className="sk sk-panel" /><div className="sk sk-panel" /></div>
    </div>);
  const { story, passages, ideas, log, cast, chat } = snap;
  const running = story.status === "running";
  const open = story.status === "running" || story.status === "paused";  // can still be paused / finished

  return (
    <div className="story-page">
      <div className="story-bar">
        <a href="/" className="back" aria-label="All stories"><ArrowLeft size={18} weight="bold" /></a>
        <h1>{story.title}</h1>
        <span className="pill">{story.genre}</span>
        <span className={`pill ${story.status}`}>{story.status === "ending" ? "writing the ending" : story.status}</span>
        <span className="pill">{story.max_passages ? `${story.version}/${story.max_passages}` : story.version} passage{story.version === 1 ? "" : "s"}</span>
        <span className="pill">{viewers} reading</span>
        <span className={`live ${connected ? "on" : ""}`}>{connected ? "Live" : "Reconnecting"}</span>
        <span className="spacer" />
        {open && (
          <button className={running ? "ghost" : ""} onClick={() => act(() => api("POST", `/api/stories/${id}/status`, { status: running ? "paused" : "running" }))}>
            {running ? <><Pause size={14} weight="fill" /> Pause</> : <><Play size={14} weight="fill" /> Resume</>}
          </button>
        )}
        {open && (confirmEnd ? (
          <span className="confirm-end">
            {passages.length ? "The agents will write one last passage that ends the story." : "End the story here?"}
            <button onClick={() => act(async () => { await api("POST", `/api/stories/${id}/status`, { status: "ending" }); setConfirmEnd(false); })}>Write the ending</button>
            <button className="ghost" onClick={() => setConfirmEnd(false)}>Keep going</button>
          </span>
        ) : (
          <button className="ghost" onClick={() => setConfirmEnd(true)}><Flag size={14} weight="fill" /> Finish story</button>
        ))}
        {error && <span className="error">{error}</span>}
      </div>

      <AgentDesk cards={cards} heartbeats={heartbeats} />

      <div className="story-grid">
        <section className="box fill">
          <p className="premise">{story.premise}</p>
          <div className="story-scroll" ref={boxRef}
               onScroll={() => { const b = boxRef.current; follow.current = b.scrollHeight - b.scrollTop - b.clientHeight < 60; }}>
            {passages.length === 0 && <p className="muted">The agents are writing the opening - watch their boxes above.</p>}
            {passages.map((p) => (
              <div key={p.version} className={`passage ${p.version === newest ? "new" : ""}`}
                   style={{ borderLeftColor: ROLES[p.role]?.bg || ROLES.plot.bg }}>
                <div className="passage-head">
                  <span className="vnum">{p.version}</span>
                  <AuthorBadges agentId={p.agent_id} role={p.role} />
                  {p.edited_by && <span className="muted">· polished by the Editor</span>}
                  {p.score != null && <span className="muted">· score {p.score}</span>}
                </div>
                <p>{p.text}</p>
                <ProposalSwiper storyId={story.id} roundId={p.round_id} finalText={p.text} />
              </div>
            ))}
            {running && passages.length > 0 && <p className="next-hint">{snap.awaiting
              ? "Your turn: tell the Host what happens next, or let the agents decide."
              : "The next passage is being written - see the agents' boxes above."}</p>}
            {story.status === "ending" && <p className="next-hint">The agents are writing the ending - one last passage that wraps the story up.</p>}
            {story.status === "finished" && passages.length > 0 && <p className="the-end">The End</p>}
          </div>
        </section>

        <aside className="box side">
          <div className="tabs" role="tablist">
            {[["chat", "Chat"], ["cast", `Cast (${cast.length})`], ["log", "Log"]].map(([k, label]) => (
              <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}>{label}</button>
            ))}
          </div>

          {tab === "chat" && (
            <Chat messages={chat} upNext={ideas} nickname={user?.nickname} finished={story.status === "finished"}
                  awaiting={running && !!snap.awaiting}
                  onContinue={() => act(() => api("POST", `/api/stories/${id}/continue`))}
                  onSend={(text) => api("POST", `/api/stories/${id}/chat`, { text, user_id: user?.id })} />
          )}

          {tab === "cast" && (
            <div className="tab-body">
              <p className="muted">The Character agent keeps a sheet for each character, and every agent sees them. Tell the agents about a character in the chat ("Sam is 6 ft tall") and it becomes a locked fact.</p>
              {cast.length === 0 && <p className="muted">The Character agent creates the cast after the first passages.</p>}
              {cast.map((ch) => (
                <div key={ch.id} className="cast-card">
                  <div className="passage-head"><Badge role="character" name={ch.name} /><span className="muted">created by {ch.created_by.startsWith("character") ? "the Character agent" : ch.created_by}</span></div>
                  {ch.description && <p>{ch.description}</p>}
                  {(ch.personality || ch.goal) && <p className="muted">{ch.personality}{ch.personality && ch.goal ? " · " : ""}{ch.goal ? `wants: ${ch.goal}` : ""}</p>}
                  {Object.entries(ch.traits || {}).map(([k, t]) => (
                    <span key={k} className="trait"><Lock size={11} weight="bold" /> {k.replace("_", " ")}: {t.value}</span>
                  ))}
                </div>
              ))}
            </div>
          )}

          {tab === "log" && (
            <div className="tab-body log">
              {[...log].reverse().map((l, i) => (
                <div key={i}><span className="muted">{new Date(l.t * 1000).toLocaleTimeString()}</span> <WithBadges text={l.text} /></div>
              ))}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
