"use client";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowRight, BookOpenText, Plus } from "@phosphor-icons/react";
import { api, useLive, useUser } from "./lib";
import { ROLES, RoleMark, TEAM } from "./agents";

const GENRES = ["mystery", "fantasy", "sci-fi", "horror", "comedy", "romance", "any"];
const STATUS = { running: "Writing", paused: "Paused", finished: "Finished" };

export default function Home({ wsBase }) {
  const userState = useUser();
  const router = useRouter();
  const [stories, setStories] = useState(null); // null = still loading
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ title: "", genre: "mystery", premise: "", max_passages: 5 });

  async function load() {
    try { setStories(await api("GET", "/api/stories")); } catch (e) { setError(e.message); setStories([]); }
  }
  useEffect(() => { load(); }, []);

  // live: new stories appear, and versions and statuses update without a refresh
  const connected = useLive("/ws/home", (m) => {
    if (m.type === "created") setStories((s) => [m.story, ...(s || []).filter((x) => x.id !== m.story.id)]);
    if (m.type === "commit") setStories((s) => (s || []).map((x) => (x.id === m.story_id ? { ...x, version: Math.max(x.version, m.version) } : x)));
    if (m.type === "status") setStories((s) => (s || []).map((x) => (x.id === m.story_id ? { ...x, status: m.status } : x)));
  }, wsBase);

  async function create(e) {
    e.preventDefault();
    setBusy(true);
    try {
      const s = await api("POST", "/api/stories", { ...form, max_passages: Number(form.max_passages), user_id: userState.user?.id });
      router.push(`/story/${s.id}`);
    } catch (err) { setError(err.message); setBusy(false); }
  }
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  return (
    <div className="page">
      <div className="cols">
        <section className="box fill">
          <div className="section-head">
            <h1>Stories</h1>
            <span className={`live ${connected ? "on" : ""}`}>{connected ? "Live" : "Connecting"}</span>
          </div>
          <div className="table-scroll">
            {stories === null && (
              <div className="story-cards">{Array.from({ length: 6 }, (_, i) => <div key={i} className="sk sk-card" />)}</div>
            )}
            {stories?.length === 0 && (
              <div className="empty">
                <BookOpenText size={36} weight="duotone" />
                <b>No stories yet</b>
                <span>Start one on the right. The agents begin writing straight away.</span>
              </div>
            )}
            {stories?.length > 0 && (
              <div className="story-cards">
                {stories.map((s) => (
                  <a key={s.id} href={`/story/${s.id}`} className="story-card">
                    <div className="story-card-top">
                      <span className={`pill ${s.status}`}>{STATUS[s.status] || s.status}</span>
                      <span className="muted">{s.genre}</span>
                    </div>
                    <b className="story-card-title">{s.title}</b>
                    <div className="story-card-foot">
                      <span className="muted">{s.version} of {s.max_passages} passages{s.created_by ? `, by ${s.created_by}` : ""}</span>
                      <ArrowRight size={16} weight="bold" className="go" />
                    </div>
                  </a>
                ))}
              </div>
            )}
          </div>
        </section>

        <div className="col-scroll">
          <section className="box">
            <h2>Start a story</h2>
            <form className="stack" onSubmit={create}>
              <label className="field">
                <span>Title</span>
                <input value={form.title} onChange={set("title")} placeholder="The Treehouse" required />
              </label>
              <label className="field">
                <span>Opening premise</span>
                <textarea rows={4} value={form.premise} onChange={set("premise")} required
                          placeholder="A boy named Sam and his dad, Mark, dig up a locked box under the old oak tree." />
                <small>Name a character or two: the agents give each one a persona.</small>
              </label>
              <div className="field-row">
                <label className="field">
                  <span>Genre</span>
                  <select value={form.genre} onChange={set("genre")}>
                    {GENRES.map((g) => <option key={g}>{g}</option>)}
                  </select>
                </label>
                <div className="field">
                  <span>Length</span>
                  <div className="segmented" role="radiogroup" aria-label="Number of passages">
                    {[2, 3, 4, 5].map((n) => (
                      <button key={n} type="button" role="radio" aria-checked={Number(form.max_passages) === n}
                              className={Number(form.max_passages) === n ? "on" : ""} onClick={() => setForm({ ...form, max_passages: n })}>{n}</button>
                    ))}
                  </div>
                </div>
              </div>
              <button type="submit" className="primary" disabled={busy}><Plus size={16} weight="bold" /> {busy ? "Starting" : "Start story"}</button>
              {error && <span className="error">{error}</span>}
            </form>
          </section>

          <section className="box">
            <h2>The team</h2>
            <div className="team-tiles">
              {[...TEAM, "persona"].map((r) => (
                <div key={r} className="team-tile">
                  <RoleMark role={r} size={30} />
                  <div><b>{ROLES[r].label}</b><span>{ROLES[r].does}</span></div>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
