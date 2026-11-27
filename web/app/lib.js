"use client";
// Helpers used by the pages in the browser.
import { useEffect, useRef, useState } from "react";

// REST call to the API (same origin: /api/... is forwarded to the API service).
export async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "content-type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join(", ") : data.detail;
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return data;
}

// The user's nickname, kept in this browser (no passwords in this prototype).
export function useUser() {
  const [user, setUser] = useState(null);
  useEffect(() => {
    try { setUser(JSON.parse(localStorage.getItem("storycloud-user"))); } catch { /* no saved user */ }
  }, []);
  async function login(nickname) {
    const u = await api("POST", "/api/users", { nickname });
    try { localStorage.setItem("storycloud-user", JSON.stringify(u)); } catch { /* private mode */ }
    setUser(u);
  }
  function logout() {
    try { localStorage.removeItem("storycloud-user"); } catch { /* ignore */ }
    setUser(null);
  }
  return { user, login, logout };
}

// A WebSocket that reconnects by itself (after a network drop, or when an API copy dies).
// wsBase comes from the server at request time; empty means "same address as this page".
export function useLive(path, onMessage, wsBase) {
  const [connected, setConnected] = useState(false);
  const handler = useRef(onMessage);
  handler.current = onMessage;
  useEffect(() => {
    let ws, timer, stopped = false;
    function open() {
      const base = wsBase || `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}`;
      ws = new WebSocket(base + path);
      ws.onopen = () => setConnected(true);
      ws.onmessage = (e) => handler.current(JSON.parse(e.data));
      ws.onclose = () => {
        setConnected(false);
        if (!stopped) timer = setTimeout(open, 2000); // try again in 2 s
      };
    }
    open();
    return () => { stopped = true; clearTimeout(timer); ws?.close(); };
  }, [path, wsBase]);
  return connected;
}

// Compact nickname control for the navbar (each page reads the same saved user).
export function NavUser() {
  const { user, login, logout } = useUser();
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  if (user) {
    return <span className="nav-user"><span className="nav-avatar">{user.nickname.slice(0, 1).toUpperCase()}</span><b>{user.nickname}</b><button className="link" onClick={() => { logout(); location.reload(); }}>Change</button></span>;
  }
  return (
    <form className="nav-user" onSubmit={async (e) => {
      e.preventDefault();
      try { await login(name.trim()); location.reload(); } catch (err) { setError(err.message); }
    }}>
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="your nickname" aria-label="nickname" />
      <button type="submit">Join</button>
      {error && <span className="error" title={error}>!</span>}
    </form>
  );
}

export function UserBar({ userState }) {
  const { user, login, logout } = userState;
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  if (user) {
    return (
      <div className="userbar">
        Signed in as <b>{user.nickname}</b> <button onClick={logout}>change</button>
      </div>
    );
  }
  return (
    <form className="userbar" onSubmit={async (e) => {
      e.preventDefault();
      try { await login(name.trim()); setError(""); } catch (err) { setError(err.message); }
    }}>
      Nickname: <input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. alice" />
      <button type="submit">Join</button> {error && <span className="error">{error}</span>}
    </form>
  );
}
