"""A storytelling agent. AGENT_ROLE chooses its speciality:

  plot       moves the story forward              (writes)
  character  inner thoughts, motives, relationships (writes)
  dialogue   what the characters say               (writes)
  editor     polishes the winning passage          (edits)
  critic     judges overall quality                (votes, with the most weight)

EVERY agent can also VOTE on other agents' proposals, judging from its own speciality, so each
agent analyses the story, proposes, evaluates others and sees whether its work wins.

Agents are STATELESS: everything they need arrives in the job, and the result goes back on the
stream the job names (reply_to). Any number of copies can run anywhere, and any copy can be
killed at any time. Agents never talk to each other directly.
"""
import difflib
import json
import os
import random
import re
import signal
import threading
import time
import urllib.error
import uuid

import redis

from . import cast
from . import common as c
from . import llm
from . import metrics

ROLE = os.getenv("AGENT_ROLE", "plot")
# Phase 2 personas: the persona-controller starts one pod per character with PERSONA_ID set. That
# pod reads only its character's own queue. Without it, a persona agent is part of the shared pool
# and plays whichever character each job names (Compose, or the fallback on Kubernetes).
PERSONA_ID = os.getenv("PERSONA_ID", "") if ROLE == "persona" else ""
PERSONA_NAME = os.getenv("PERSONA_NAME", "")
ME = f"{ROLE}-{PERSONA_ID + '-' if PERSONA_ID else ''}{c.NODE}-{uuid.uuid4().hex[:4]}"
STREAM = c.persona_jobs(PERSONA_ID) if PERSONA_ID else c.jobs(ROLE)
CLAIM_IDLE_MS = int(os.getenv("CLAIM_IDLE_MS", "30000"))  # take over jobs a dead agent held this long

state = {"id": ME, "role": ROLE, "node": c.NODE, "model": llm.label(), "status": "idle",
         "jobs": 0, "wins": 0, "last_ms": None, "tok_per_s": None}
if PERSONA_ID:  # the orchestrator routes this character's jobs here while this heartbeat lives
    state.update(character_id=PERSONA_ID, character=PERSONA_NAME, story_id=os.getenv("PERSONA_STORY", ""),
                 pod=os.getenv("POD_NAME", ""))


def heartbeat(r):
    r.set(f"agent:{ME}", json.dumps(state), ex=10)  # disappears 10 s after the agent stops
    c.alive()  # for the Kubernetes liveness probe


def story_text(ctx):
    lines = [f"Premise: {ctx['premise']}"]
    if ctx.get("cast"):  # the persona agents' character sheets (with readers' LOCKED facts)
        lines.append("Characters:\n" + "\n".join("- " + cast.sheet_text(ch) for ch in ctx["cast"]))
    lines.append("Most recent passages:")
    lines += ctx["recent"] or ["(nothing yet - write the opening)"]
    return "\n".join(lines)


PREAMBLE = re.compile(r"^\s*(here(?:'s| is)|sure|certainly|okay|ok)\b[^:\n]{0,60}:\s*", re.I)


def clean(text, limit=900):
    """Tidy a model reply: strip chatty preambles ("Here's the polished passage:") and quotes."""
    text = PREAMBLE.sub("", text.strip()).strip()
    # remove quotes only when they wrap the WHOLE reply - a passage that starts with dialogue
    # ('"Uh-oh," Mark said...') must keep its opening quote
    if len(text) > 1 and text[0] == text[-1] == '"' and text.count('"') == 2:
        text = text[1:-1].strip()
    return text[:limit]


def whole_sentences(text):
    """Models stop at the token limit, often mid-sentence: cut back to the last full sentence."""
    text = clean(text)
    ends = [m.end() for m in re.finditer(r'[.!?]["”\']?(\s|$)', text)]
    return text[: ends[-1]].strip() if ends else text


TEAM = "You are the {name} agent in a team of AI agents writing one shared story. "
RULES = " Keep names and facts consistent with the story so far. Write ONLY the passage: no titles, no notes."

# ---- writing ----------------------------------------------------------------------------

WRITE_SYSTEM = {
    "plot": TEAM.format(name="Plot") + "Write the next passage: 2 or 3 sentences that move the plot forward "
            "with a new event, discovery or complication." + RULES,
    "character": TEAM.format(name="Character") + "Write the next passage: 2 or 3 sentences that deepen a "
                 "character - their thoughts, motives, fears, or a change in a relationship." + RULES,
    "dialogue": TEAM.format(name="Dialogue") + "Write the next passage as a short exchange of 2 to 4 lines "
                "of dialogue in quotation marks, each in the speaker's own voice, with brief tags." + RULES,
}

MOCK_WRITE = {
    "plot": ["The wind turned without warning, carrying a bell's toll from somewhere out at sea.",
             "She found a second bottle wedged between the rocks, its cork still warm.",
             "A fishing boat appeared on the horizon, though the harbour log said none were out."],
    "character": ["She realised she wasn't afraid of the message; she was afraid it was true.",
                  "For the first time in years, he wished his brother were there to argue with."],
    "dialogue": ['"You wrote this," he said. "Don\'t pretend you didn\'t." "Not yet," she whispered.',
                 '"How long have you known?" she asked. "Since the lamp went out," he said.'],
}


class Drafts:
    """Publishes text WHILE it is being written, at most ~3 times a second.

    Drafts are throwaway: Pub/Sub only, never stored; a viewer who misses one loses nothing.
    Only the passage that wins the vote is committed. Fast, eventually consistent drafts on one
    side; a strongly consistent story on the other.
    """

    def __init__(self, r, job, kind):
        self.r, self.job, self.kind, self.sent = r, job, kind, 0.0

    def __call__(self, text, done=False):
        if not done and time.time() - self.sent < 0.33:
            return
        self.sent = time.time()
        self.r.publish(c.updates(self.job["story_id"]), json.dumps({
            "type": "draft", "kind": self.kind, "round": int(self.job["round"]), "agent": ME, "role": ROLE,
            "model": llm.label(), "text": clean(text), "done": done, **persona_label(self.job)}))


def do_write(r, job, ctx):
    prompt = story_text(ctx)
    if job.get("idea") and job.get("steer") == "1":
        prompt += f"\nA reader is STEERING the story. Make this happen in this passage: {job['idea']}"
    elif job.get("idea"):
        prompt += f"\nA reader suggested this - work it in naturally: {job['idea']}"
    prompt += "\nNext passage:"
    drafts = Drafts(r, job, "write")
    text = whole_sentences(llm.generate(WRITE_SYSTEM[ROLE], prompt, lambda: random.choice(MOCK_WRITE[ROLE]),
                                        max_tokens=160, on_text=drafts))
    drafts(text, done=True)
    return {"type": "proposal", "text": text}


# ---- editing ----------------------------------------------------------------------------

EDIT_SYSTEM = (TEAM.format(name="Editor") + "Copy-edit the passage you are given, changing as LITTLE as "
               "possible: fix only clear mistakes in grammar, spelling, punctuation and tense, and remove a "
               "word that is obviously repeated. Do NOT rewrite or reorder sentences, do NOT add or remove "
               "sentences, keep every name, event and line of dialogue, and keep every quotation mark. "
               "If the passage is already correct, return it unchanged. Return ONLY the passage itself: "
               "start directly with its first word, with no introduction such as \"Here is the passage:\".")


QUOTES = ('"', "\u201c", "\u201d")


def quote_marks(text):
    return sum(text.count(q) for q in QUOTES)


def do_edit(r, job, ctx):
    original = job["text"]
    # Only the passage itself: given the whole story, a small model tends to "polish" it into
    # a copy of an earlier passage.
    prompt = f"Passage to polish:\n{original}\n\nImproved passage:"
    drafts = Drafts(r, job, "edit")
    words = len(original.split())
    text = whole_sentences(llm.generate(EDIT_SYSTEM, prompt, lambda: original, temperature=0.1,
                                        max_tokens=int(words * 1.8) + 20, on_text=drafts))
    # Guardrail: accept the edit only if it is still recognisably the same passage.
    similar = difflib.SequenceMatcher(None, original.lower(), text.lower()).ratio()
    ratio = len(text) / max(len(original), 1)
    # ...and it must not lose or add quotation marks (an edit once dropped a closing quote)
    accepted = similar >= 0.5 and 0.6 <= ratio <= 1.4 and quote_marks(text) == quote_marks(original)
    drafts(text if accepted else original, done=True)
    return {"type": "edit", "text": text if accepted else original, "accepted": int(accepted),
            "similarity": round(similar, 2)}


# ---- voting: every agent judges from its own speciality ---------------------------------

FOCUS = {
    "critic": "overall coherence with the story, interest, and writing quality",
    "plot": "whether it moves the story forward in a believable, interesting way",
    "character": "whether the characters act consistently with who they are",
    "dialogue": "whether any speech sounds natural and fits each speaker",
    "editor": "clarity, grammar and flow of the writing",
}


# Small models give almost everything "7" (every vote in a 3-round test was 7.0), which makes the
# vote a coin toss. Anchors + one decimal spread the scores so the better proposal can win.
SCALE = ("Use the WHOLE scale, with one decimal: 3.0 = has a real problem (contradicts the story, "
         "repeats it, or is confusing), 5.0 = acceptable but flat, 7.0 = good, 9.0 = excellent and "
         "surprising. Be strict: most passages are between 4.0 and 8.0, and two passages rarely deserve the same score.")


def do_vote(r, job, ctx):
    if ROLE == "persona":  # a persona judges a passage about ITSELF: "would I really do this?"
        ch = json.loads(job["character"])
        system = (f"You ARE {ch['name']}, a character in a story. Your character sheet: {cast.sheet_text(ch)}\n"
                  f"Judge the PROPOSED next passage: does it show {ch['name']} as you really are - your "
                  f"personality, your goals, your locked facts? {SCALE} Reply in exactly this format:\n"
                  "SCORE: <number 1.0-10.0>\nREASON: <one short sentence, in your own voice>")
    else:
        system = (TEAM.format(name=ROLE.capitalize()) + f"Judge the PROPOSED next passage for {FOCUS[ROLE]}. "
                  f"{SCALE} Reply in exactly this format:\nSCORE: <number 1.0-10.0>\nREASON: <one short sentence>")
    prompt = story_text(ctx) + f"\nPROPOSED next passage: {job['text']}\n"
    reply = llm.generate(system, prompt, lambda: f"SCORE: {random.randint(3, 9)}\nREASON: (mock score)",
                         max_tokens=60, temperature=0.2)  # judging: short and steady
    m = re.search(r"SCORE:\s*(\d+(?:\.\d+)?)", reply, re.I) or re.search(r"(\d+(?:\.\d+)?)", reply)
    score = min(10.0, max(1.0, float(m.group(1)))) if m else 5.0  # models don't always obey formats
    reason = re.search(r"REASON:\s*(.+)", reply, re.I)
    return {"type": "vote", "proposal_id": job["proposal_id"], "score": score, "weight": job.get("weight", "1"),
            "reason": clean(reason.group(1) if reason else reply, 200), **persona_label(job)}


def persona_label(job):
    """Persona results carry the character's name, so the UI can show "PERSONA: Sam"."""
    return {"character": json.loads(job["character"])["name"]} if ROLE == "persona" and job.get("character") else {}


# ---- character agent: create the cast (one persona agent per character) ------------------

CAST_SYSTEM = (
    TEAM.format(name="Character") + "Write a short character sheet for EACH character you are given, using "
    "only what the story says about them (you may infer personality and goals from how they act). Each "
    "sheet becomes that character's own persona agent. Keep each field short and specific. "
    "Use exactly the names you are given - do not add anyone else."
)


def candidate_names(ctx, known):
    """WHO joins the cast is decided by rules, not the model: names that really occur in the
    premise or passages (at least twice, or once in the premise), not already in the cast.
    A small model asked to "find characters" invented people who weren't in the story."""
    text = ctx["premise"] + " " + " ".join(ctx["recent"])
    known_l = {k.lower() for k in known} | {k.split()[0].lower() for k in known}
    names = []
    # every capitalised word is a candidate, even if it appears only ONCE: a writer that names
    # a character once ("Silas, a veteran night guard") must get it locked before the next passage
    # renames them. Sentence adverbs ("Suddenly,") and -ing words ("Unsettling is the point") are not names.
    words = re.findall(r"\b[A-Z][a-z]{2,}\b", text)
    for name in dict.fromkeys(words):
        if name.lower() in known_l or name in COMMON_CAPS or name in NOT_NAMES or name.endswith(("ly", "ing")):
            continue
        if re.search(rf"\b{name}\b\s+({PERSON_VERBS})\b", text) \
                or re.search(rf"\b{name},\s+(a|an)\s+\w+", text) \
                or re.search(rf"\b(named|called|his|her)\s+(\w+\s)?{name}\b", text) or text.count(name) >= 3:
            names.append(name)  # it behaves like a person: speaks, acts, or is introduced as one
    return names[:3]


def do_cast(r, job, ctx):
    known = json.loads(job["known"])
    names = candidate_names(ctx, known)
    if not names:
        return {"type": "cast", "story_id": job["story_id"], "characters": "[]"}
    prompt = (story_text(ctx) + f"\n\nWrite character sheets for exactly these characters: {', '.join(names)}\n"
              "Character sheets (JSON):")

    def mock():
        return json.dumps({"characters": [{"name": n, "description": "(mock) someone in the story", "personality": "curious",
                                           "voice": "plain", "goal": "find out the truth"} for n in names]})
    schema = {**cast.CAST_SCHEMA, "properties": {"characters": {**cast.CAST_SCHEMA["properties"]["characters"],
                                                                "maxItems": len(names)}}}
    reply = llm.generate(CAST_SYSTEM, prompt, mock, max_tokens=500, temperature=0.3, json_mode=schema)
    # guardrail: keep only the names we asked about (the model may still add or rename people)
    wanted = {n.lower(): n for n in names}
    found = []
    for ch in cast.normalise_cast(json.loads(reply)):
        key = next((w for w in wanted if ch["name"].lower() == w or ch["name"].lower().split()[0] == w), None)
        if key:
            found.append({**ch, "name": wanted.pop(key)})
    return {"type": "cast", "story_id": job["story_id"], "characters": json.dumps(found)}


# ---- persona: speak as one character in a scene ------------------------------------------

def do_line(r, job, ctx):
    ch = json.loads(job["character"])
    scene = json.loads(job["scene"])
    other = job["others"].split("|")[0]
    system = (f"You ARE {ch['name']}, a character in a story. Stay in character.\n"
              f"Your character sheet: {cast.sheet_text(ch)}\n"
              + (f"How you speak: {ch['voice']}\n" if ch.get("voice") else "")
              + f"Say your NEXT line to {other}.\n"
              "- line: ONLY the words you say out loud, as yourself ('I', 'we', 'you'). One or two short "
              "sentences. No narration, no description, never your own name.\n"
              "- action: what you do while saying it, a few words.\n"
              'Example: {"line": "Dad, why is the box humming? Should we even open it?", "action": "stepping back"}\n'
              "Never contradict your locked facts.")
    prompt = (story_text(ctx) + f"\n\nIn this scene: you ({ch['name']}) and {other}.\n"
              "The scene so far:\n" + ("\n".join(f'{who}: "{line}"' for who, line in scene) or "(you speak first)")
              + f"\n\nYour next line, {ch['name']} (JSON):")
    mock = lambda: json.dumps({"line": random.choice(["Where were you last night?", "I can't tell you that.",
                                                      "You know exactly what this means."]), "action": "quietly"})
    drafts = Drafts(r, job, "persona")
    line, action = "", ""
    for attempt in range(2):  # one retry if the model narrates instead of speaking
        reply = llm.generate(system, prompt, mock, max_tokens=100, temperature=0.8 if attempt == 0 else 0.5,
                             json_mode=cast.LINE_SCHEMA, on_text=lambda t: drafts(f"{ch['name']}: {t}"))
        out = json.loads(reply)
        line, action = clean(str(out.get("line", "")), 240), clean(str(out.get("action", "")), 80)
        if cast.is_speech(line, ch["name"]):
            break
    drafts(f'{ch["name"]}: "{line}"', done=True)
    return {"type": "line", "character": ch["name"], "line": line, "action": action,
            "speech": int(cast.is_speech(line, ch["name"]))}


# ---- host: understand what readers say in the chat ---------------------------------------

CHAT_SYSTEM = (
    "You are the Host agent of a live story written by a team of AI agents. Readers talk to you in a chat. "
    "Work out what the reader wants and fill in the JSON:\n"
    "- intent 'character_trait': the reader states a fact about a character (looks, age, job, a skill...). "
    "Put the character's name in 'character' and each fact in 'traits' as a short key and value, "
    'e.g. "Sam is 6ft" -> character "Sam", traits [{"key": "height", "value": "6 ft"}].\n'
    "- intent 'steer': the reader wants something to happen NEXT. Put it in 'direction'.\n"
    "- intent 'suggestion': an idea for later, not urgent. Put it in 'direction'.\n"
    "- intent 'question': the reader asks about the story. Answer it in 'reply'.\n"
    "- intent 'other': anything else.\n"
    "Always write a short, friendly 'reply' to the reader saying what will happen."
)


def rule_intent(text, cast_names):
    """Read the obvious cases with RULES first; a 1B model copied old facts from the context
    instead of reading the new message ("Next, Sam dies" came back as "Sam: age 12, 6 ft")."""
    low = text.strip().lower()
    if re.match(r"^(next|then|now|after that|make|let|have|i want|what if|suddenly|later)\b", low):
        return "steer", ""
    if low.endswith("?") or re.match(r"^(who|what|why|how|where|when|does|did|can|could|will)\b", low):
        return "question", ""
    m = re.match(r"^\s*([a-z][\w'-]*)\s+(is|was|has|had|looks|wears|can|can't|cannot|likes|hates|loves|lives|works)\b",
                 text.strip(), re.I)
    firsts = {n.split()[0].lower(): n for n in cast_names}
    if m and (m.group(1).lower() in firsts or m.group(1)[0].isupper()) and m.group(1).lower() not in ("it", "this", "that", "there"):
        return "character_trait", firsts.get(m.group(1).lower(), m.group(1).capitalize())
    return None, ""


def grounded(value, text):
    """Guardrail: a trait value must use words the reader actually wrote."""
    squash = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # "6 ft" and "6ft" are the same words
    if squash(value) and squash(value) in squash(text):
        return True
    words = {w for w in re.findall(r"[a-z0-9]{2,}", value.lower())}
    said = {w for w in re.findall(r"[a-z0-9]{2,}", text.lower())}
    return bool(words & said)


def do_chat(r, job, ctx):
    cast_names = json.loads(job["cast"])
    text = job["text"].strip()
    # the host gets the story, but NOT the character sheets' locked facts (it copied them)
    brief = {**ctx, "cast": [{"name": ch["name"], "description": ch.get("description", "")} for ch in ctx.get("cast", [])]}
    prompt = (story_text(brief) + f"\n\nCharacters in the cast: {', '.join(cast_names) or 'none yet'}\n"
              f"Reader's NEW message (read only this): {text}\nYour reading of it (JSON):")

    def mock():  # tiny rule-based reading, so mock mode still exercises the whole flow
        m = re.match(r"\s*(\w+)\s+(?:is|was|has)\s+(.+)", job["text"], re.I)
        if m and m.group(1).capitalize() in [n.split()[0] for n in cast_names]:
            return json.dumps({"intent": "character_trait", "character": m.group(1), "direction": "",
                               "traits": [{"key": "detail", "value": m.group(2)}], "reply": "Got it."})
        return json.dumps({"intent": "steer", "character": "", "traits": [], "direction": job["text"],
                           "reply": "The plot agent will make that happen next."})
    reply = llm.generate(CHAT_SYSTEM, prompt, mock, max_tokens=300, temperature=0.2, json_mode=cast.CHAT_SCHEMA)
    reading = cast.normalise_chat(json.loads(reply))
    # rules win over the model where they are sure; the model's details must be grounded
    intent, who = rule_intent(text, cast_names)
    if intent:
        reading["intent"] = intent
    if reading["intent"] in ("steer", "suggestion"):
        reading["direction"] = re.sub(r"^(next|then|now|after that)[,:]?\s*", "", text, flags=re.I).strip() or text
    if reading["intent"] == "character_trait":
        reading["character"] = who or reading["character"]
        reading["traits"] = [t for t in reading["traits"] if grounded(t["value"], text)]
        if not reading["traits"]:  # nothing usable from the model: keep the reader's own words
            rest = re.sub(rf"^\s*{re.escape(reading['character'].split()[0] if reading['character'] else '')}\s+", "", text, flags=re.I)
            rest = re.sub(r"^(is|was|has|had)\s+", "", rest.strip(), flags=re.I)  # "is 6ft tall" -> "6ft tall"
            reading["traits"] = [{"key": "detail", "value": rest[:80]}]
    return {"type": "chat", "story_id": job["story_id"], "message_id": job["message_id"],
            "text": job["text"], "user_id": job.get("user_id", ""), "reading": json.dumps(reading)}


# ---- names: a rule-based hint for the character agent's cast search ---------------------

# verbs that only a PERSON does (a list, not "any -ed word": "the Museum amplified" is not a person)
PERSON_VERBS = "|".join((
    "said asked replied answered whispered murmured muttered shouted called cried laughed sighed gasped "
    "smiled frowned grinned nodded shrugged stared glanced looked watched noticed saw heard knew thought "
    "felt wondered realised realized decided hesitated paused turned walked ran stepped stood sat leaned "
    "reached opened grabbed held lowered raised began continued added was is had").split())
NOT_NAMES = {"However", "Still", "Now", "Later", "Meanwhile", "Instead", "Perhaps", "Maybe", "Finally",
             "Outside", "Inside", "Tonight", "Today", "Tomorrow", "Yesterday", "Somewhere", "Everyone",
             "Someone", "Nobody", "Nothing", "Something", "Everything", "Why", "How", "Who", "Where"}
COMMON_CAPS = {"The", "A", "An", "She", "He", "It", "They", "Her", "His", "But", "As", "In", "I", "If", "We",
               "You", "This", "That", "When", "Then", "There", "What", "With", "For", "And", "Not", "No", "Yes"}


def likely_names(premise, passages, old):
    """Capitalised words that appear at least twice and aren't common sentence starters."""
    counts = {}
    for word in re.findall(r"\b[A-Z][a-z]{2,}\b", premise + " " + " ".join(passages)):
        if word not in COMMON_CAPS:
            counts[word] = counts.get(word, 0) + 1
    known = [ch["name"] for ch in old.get("characters", [])]
    return list(dict.fromkeys(known + [w for w, n in sorted(counts.items(), key=lambda x: -x[1]) if n >= 2]))[:10]


KINDS = {"write": do_write, "edit": do_edit, "vote": do_vote,
         "cast": do_cast, "line": do_line, "chat": do_chat}
STALE_CHECKED = {"write", "edit", "vote", "line"}  # cast and chat jobs are never stale


def activity(r, job, kind, phase, **extra):
    """Tell the story's viewers what this agent is doing (start / done / failed), so the UI can
    show every agent's work in its own box. Pub/Sub only: purely for watching, never stored."""
    try:
        r.publish(c.updates(job["story_id"]), json.dumps({
            "type": "activity", "phase": phase, "agent": ME, "role": ROLE, "kind": kind,
            "round": job.get("round"), "t": round(time.time(), 2), **persona_label(job), **extra}))
    except Exception:
        pass  # watching is optional; the work itself must carry on


def outcome(kind, job, result):
    """A short summary of a finished job, for the agent's box in the UI."""
    if kind == "vote":
        return {"score": result["score"], "reason": result["reason"], "judged": job["text"][:160]}
    if kind == "edit":
        return {"text": result["text"], "accepted": result.get("accepted", 1)}
    if kind == "cast":
        names = [ch["name"] for ch in json.loads(result["characters"])]
        return {"text": ("Found new characters: " + ", ".join(names)) if names else "No new characters this time."}
    if kind == "line":
        return {"text": f'"{result["line"]}"'}
    if kind == "chat":
        reading = json.loads(result["reading"])
        return {"text": f"Understood as: {reading['intent'].replace('_', ' ')}", "said": job["text"][:160]}
    return {"text": result.get("text", "")}


def handle(r, msg_id, job):
    stream = STREAM
    kind = job.get("kind") or ("vote" if ROLE == "critic" else "write")
    try:
        # adapt: if the story has moved on since this job was made, the work is pointless
        kind = job.get("kind") or ("vote" if ROLE == "critic" else "write")
        current = r.get(c.version_key(job["story_id"]))
        if kind in STALE_CHECKED and current is not None and int(current) != int(job["base_version"]):
            print(f"skip stale job {msg_id} (story at v{current}, job for v{job['base_version']})", flush=True)
            metrics.JOBS.labels(ROLE, kind, "stale").inc()
            return
        state["status"] = f"{kind} for story {job['story_id']}"
        heartbeat(r)
        activity(r, job, kind, "start", **({"judged": job["text"][:160]} if kind in ("vote", "edit") else {}))
        started = time.time()
        metrics.BUSY.labels(ROLE).set(1)
        result = KINDS[kind](r, job, json.loads(job["context"]))
        result.update(round=job["round"], author=ME, role=ROLE, node=c.NODE, model=llm.label())
        r.xadd(job["reply_to"], result)
        activity(r, job, kind, "done", **outcome(kind, job, result))
        state["jobs"] += 1
        state["last_ms"] = int((time.time() - started) * 1000)
        state["tok_per_s"] = llm.last["tok_per_s"]
        metrics.JOBS.labels(ROLE, kind, "ok").inc()
        metrics.JOB_SECONDS.labels(ROLE, kind).observe(time.time() - started)
        if llm.last.get("tokens") and llm.last.get("gen_seconds"):  # count both or neither: speed = tokens / seconds
            metrics.TOKENS.labels(ROLE).inc(llm.last["tokens"])
            metrics.GEN_SECONDS.labels(ROLE).inc(llm.last["gen_seconds"])
        if llm.last.get("tok_per_s"):
            metrics.TOK_PER_S.labels(ROLE).set(llm.last["tok_per_s"])
        print(f"round {job['round']}: {kind} sent in {state['last_ms']} ms "
              f"({llm.last['tokens']} tokens, {state['tok_per_s'] or '-'} tok/s, {llm.label()})", flush=True)
    except Exception as e:  # one bad job (or a failed model call) must not kill the agent
        tries = int(job.get("tries", "0"))
        # the model server being down (restarting, not ready yet) is TEMPORARY: put the job back
        # in the queue rather than losing it (a reader's chat message, a cast search...)
        if isinstance(e, (urllib.error.URLError, ConnectionError, TimeoutError)) and tries < 3:
            r.xadd(stream, {**job, "tries": tries + 1}, maxlen=5000, approximate=True)
            print(f"job {msg_id}: model unreachable ({e!r}), re-queued (try {tries + 1} of 3)", flush=True)
            metrics.JOBS.labels(ROLE, kind, "requeued").inc()
            time.sleep(5)  # give the model server a moment before anyone retries
        else:
            print(f"job {msg_id} failed: {e!r}", flush=True)
            metrics.JOBS.labels(ROLE, kind, "failed").inc()
            activity(r, job, kind, "failed", text=str(e)[:120])
    finally:
        r.xack(stream, c.GROUP, msg_id)  # done with it: remove from this group's pending list
        metrics.BUSY.labels(ROLE).set(0)
        state["status"] = "idle"
        heartbeat(r)


def heartbeat_forever(r):
    """Background thread: keep the heartbeat fresh even during a long model call (on a busy CPU a
    call can take over a minute - longer than the 10 s expiry - and the agent looked "offline")."""
    while True:
        try:
            heartbeat(r)
        except Exception:
            pass
        time.sleep(3)


def main():
    if ROLE not in c.ROLES:
        raise SystemExit(f"unknown AGENT_ROLE {ROLE!r}")
    r = c.connect_redis()
    c.ensure_groups(r)
    stream = STREAM
    c.ensure_group(r, stream)  # a character's own queue isn't one of the fixed ones
    threading.Thread(target=heartbeat_forever, args=(r,), daemon=True).start()
    # Create every series at 0 NOW. Prometheus' increase()/rate() compare samples it has seen; a
    # counter that first appears already at 1 looks like "no change", so its first event is lost.
    metrics.TOKENS.labels(ROLE)
    metrics.GEN_SECONDS.labels(ROLE)
    for kind in KINDS:
        metrics.JOB_SECONDS.labels(ROLE, kind)
        for outcome in ("ok", "failed", "requeued", "stale"):
            metrics.JOBS.labels(ROLE, kind, outcome)
    metrics.serve()  # GET :9100/metrics for Prometheus
    print(f"{ME} ready (model: {llm.label()}, queue: {stream}"
          f"{', playing ' + PERSONA_NAME if PERSONA_NAME else ''})", flush=True)

    # GRACEFUL SHUTDOWN. Kubernetes stops a pod with SIGTERM, then kills it 30 s later. A program
    # running as PID 1 in a container ignores SIGTERM unless it handles it, so an old pod kept
    # taking new jobs during a rolling update and was killed mid-job (a reader's chat was lost).
    # Now: on SIGTERM, take no new jobs, finish the current one, and exit cleanly.
    stopping = threading.Event()
    def stop(*_):
        stopping.set()
        state["stopping"] = True  # heartbeat says so: the orchestrator stops routing a character here
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    last_claim = 0.0
    while not stopping.is_set():
        try:
            heartbeat(r)
            # fault tolerance: pick up jobs that a crashed agent took but never finished
            if time.time() - last_claim > 10:
                last_claim = time.time()
                _, claimed, *_ = r.xautoclaim(stream, c.GROUP, ME, CLAIM_IDLE_MS, "0-0", count=5)
                for msg_id, job in claimed:
                    print(f"claimed abandoned job {msg_id}", flush=True)
                    handle(r, msg_id, job)
            # wait up to 2 s for a new job (">" = never delivered to anyone in the group)
            for _, msgs in r.xreadgroup(c.GROUP, ME, {stream: ">"}, count=1, block=2000) or []:
                for msg_id, job in msgs:
                    handle(r, msg_id, job)
        except redis.ResponseError as e:
            if "NOGROUP" not in str(e):
                raise
            c.ensure_groups(r)  # Redis was emptied (restarted without a disk): recreate the queues
            c.ensure_group(r, stream)
        except redis.ConnectionError:
            print("lost redis, retrying", flush=True)
            time.sleep(2)
    # stopping: leave the group cleanly. Jobs delivered to us but not started stay pending,
    # and another agent claims them (XAUTOCLAIM) - nothing is lost.
    # A character's OWN pod is different: nobody else reads its queue, so it hands its unstarted
    # jobs back to the shared persona pool (found in the phase 2 failover test).
    if PERSONA_ID:
        try:
            hand_back(r, stream)
        except redis.RedisError as e:
            print(f"could not hand back jobs: {e!r}", flush=True)
    r.delete(f"agent:{ME}")  # vanish from the live team list at once, not 10 s later
    print(f"{ME}: shutdown requested - finished my current job, exiting", flush=True)


def hand_back(r, stream):
    """Move every job still waiting in this character's queue (delivered to us but not started,
    or never delivered) to the shared persona queue, where the pool plays the character instead.
    The job carries the character sheet, so any persona agent can do it."""
    moved = 0
    pending = r.xpending_range(stream, c.GROUP, "-", "+", 100, consumername=ME)
    ids = [p["message_id"] for p in pending]
    for _, msgs in r.xreadgroup(c.GROUP, ME, {stream: ">"}, count=100) or []:  # no block: just what's there
        ids += [msg_id for msg_id, _ in msgs]
    for msg_id in ids:
        for _, job in r.xrange(stream, msg_id, msg_id):
            r.xadd(c.jobs("persona"), job, maxlen=5000, approximate=True)
            moved += 1
        r.xack(stream, c.GROUP, msg_id)
    if moved:
        print(f"{ME}: handed {moved} unstarted job(s) back to the shared persona pool", flush=True)


if __name__ == "__main__":
    main()
