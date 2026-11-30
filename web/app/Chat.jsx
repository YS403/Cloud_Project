"use client";
// The reader's way to work with the agents: just chat. The Host agent works out what each
// message means (a character fact, steering, a question...) and answers here.
import { useEffect, useRef, useState } from "react";
import { ArrowBendDownRight, ArrowUp, ChatCircleText } from "@phosphor-icons/react";
import { Badge, RoleMark } from "./agents";

const STARTERS = [
  { label: "Make something happen", text: "Next, " },
  { label: "Describe a character", text: "The boy is " },
  { label: "Ask about the story", text: "Who is " },
];

// After each passage the story WAITS for its readers: say what happens next, or let the agents decide.
export default function Chat({ messages, upNext, onSend, nickname, finished, awaiting = false, onContinue }) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const listRef = useRef(null);
  const inputRef = useRef(null);

  useEffect(() => {  // always show the newest message
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages.length]);

  useEffect(() => {  // grow the box with its text, like Claude's composer
    const el = inputRef.current;
    if (el) { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 160) + "px"; }
  }, [text]);

  async function send() {
    const t = text.trim();
    if (!t || sending) return;
    setSending(true);
    try { await onSend(t); setText(""); setError(""); } catch (e) { setError(e.message); }
    setSending(false);
    inputRef.current?.focus();
  }

  // the host hasn't answered the reader's latest message yet: show it "thinking"
  const last = messages[messages.length - 1];
  const waiting = last && !last.role;

  return (
    <div className="chat">
      <div className="chat-list" ref={listRef}>
        {messages.length === 0 && (
          <div className="chat-empty">
            <b>Talk to the agents.</b>
            <span>Tell them what should happen, describe a character ("Sam is 6 ft tall"), or ask about the story.
              The Host agent reads every message and passes it to the right agent.</span>
          </div>
        )}
        {messages.map((m) => m.role ? (
          <div key={m.id} className="msg agent">
            <RoleMark role={m.role} size={28} />
            <div className="bubble">
              <div className="msg-head"><Badge role={m.role} small />{m.intent && m.intent !== "prompt" && <span className="intent">{m.intent.replace("_", " ")}</span>}</div>
              {m.text}
            </div>
          </div>
        ) : (
          <div key={m.id} className="msg reader">
            <div className="bubble">
              <div className="msg-head"><b>{m.author}</b></div>
              {m.text}
            </div>
          </div>
        ))}
        {waiting && (
          <div className="msg agent">
            <RoleMark role="host" size={28} />
            <div className="bubble thinking"><Badge role="host" small /> reading your message<span className="dots3"><i /><i /><i /></span></div>
          </div>
        )}
      </div>

      {upNext.length > 0 && (
        <div className="upnext">
          <span className="muted">Up next:</span>
          {upNext.map((i) => <span key={i.id} className={`upnext-item ${i.steer ? "steer" : ""}`}>{i.steer && <ArrowBendDownRight size={12} weight="bold" />}{i.text}</span>)}
        </div>
      )}

      {finished ? (
        <div className="composer"><span className="hint">This story is finished, so the chat is closed. Start a new story to keep writing.</span></div>
      ) : (
      <div className="composer">
        {awaiting && (
          <div className="steer-window" role="status">
            <ChatCircleText size={16} weight="bold" />
            <span><b>Your turn: what happens next?</b> Type it below.</span>
            <button type="button" className="ghost small" onClick={onContinue}>Let the agents decide</button>
          </div>
        )}
        <div className="starters">
          {STARTERS.map((s) => (
            <button key={s.label} type="button" className="starter" onClick={() => { setText(s.text); inputRef.current?.focus(); }}>{s.label}</button>
          ))}
        </div>
        <div className="composer-box">
          <textarea ref={inputRef} rows={1} value={text} maxLength={500}
                    placeholder={`Message the agents${nickname ? ` as ${nickname}` : ""}...`}
                    onChange={(e) => setText(e.target.value)}
                    onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
          <button className="send" onClick={send} disabled={!text.trim() || sending} aria-label="Send"><ArrowUp size={16} weight="bold" /></button>
        </div>
        {error && <span className="error">{error}</span>}
        <span className="hint">Enter to send · Shift+Enter for a new line</span>
      </div>
      )}
    </div>
  );
}
