"""The cast (characters as persona agents) and reader chat: shared shapes and helpers.

Each character in a story has a CHARACTER SHEET (PostgreSQL table `characters`). The sheet is the
persona agent's identity: whichever persona worker takes a job for "Sam" becomes Sam for that
job. (Phase 2, on Kubernetes: one Deployment per character.) Traits a reader sets in the chat
are LOCKED: they go into every prompt and beat anything a model invents.
"""
import re

# ---- JSON schemas: the model server constrains generation to these (step 5b) --------------

_STR = lambda n: {"type": "string", "maxLength": n}

CAST_SCHEMA = {  # the character agent's answer: NEW characters it found
    "type": "object",
    "properties": {"characters": {"type": "array", "maxItems": 4, "items": {
        "type": "object",
        "properties": {"name": _STR(40), "description": _STR(160), "personality": _STR(120),
                       "voice": _STR(100), "goal": _STR(120)},
        "required": ["name", "description", "personality", "voice", "goal"]}}},
    "required": ["characters"],
}

INTENTS = ["character_trait", "steer", "suggestion", "question", "other"]
CHAT_SCHEMA = {  # the host agent's reading of one chat message
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": INTENTS},
        "character": _STR(40),
        "traits": {"type": "array", "maxItems": 4, "items": {
            "type": "object", "properties": {"key": _STR(30), "value": _STR(80)}, "required": ["key", "value"]}},
        "direction": _STR(300),
        "reply": _STR(300),
    },
    "required": ["intent", "character", "traits", "direction", "reply"],
}

LINE_SCHEMA = {  # one persona's turn in a scene
    "type": "object",
    "properties": {"line": _STR(240), "action": _STR(80)},
    "required": ["line", "action"],
}


# ---- validation (guardrails on model output) ------------------------------------------------

def clean_name(name):
    name = re.sub(r"[^\w .'-]", "", str(name or "")).strip()
    return name[:40]


def normalise_cast(obj):
    out = []
    for ch in (obj or {}).get("characters", []) if isinstance(obj, dict) else []:
        if not isinstance(ch, dict):
            continue
        name = clean_name(ch.get("name"))
        if len(name) < 2 or name.lower() in {"narrator", "unknown", "the inspector"}:
            continue
        out.append({"name": name, **{k: str(ch.get(k, "")).strip()[:160]
                                     for k in ("description", "personality", "voice", "goal")}})
    return out[:4]


def trait_key(key):
    return re.sub(r"[^a-z0-9_]", "", str(key).lower().replace(" ", "_"))[:30] or "detail"


def normalise_chat(obj):
    if not isinstance(obj, dict):
        raise ValueError("not an object")
    intent = obj.get("intent") if obj.get("intent") in INTENTS else "other"
    traits = [{"key": trait_key(t.get("key")), "value": str(t.get("value", "")).strip()[:80]}
              for t in obj.get("traits") or [] if isinstance(t, dict) and str(t.get("value", "")).strip()]
    return {"intent": intent, "character": clean_name(obj.get("character")), "traits": traits[:4],
            "direction": str(obj.get("direction", "")).strip()[:300],
            "reply": str(obj.get("reply", "")).strip()[:300]}


# ---- text helpers -----------------------------------------------------------------------------

def sheet_text(ch):
    """One character's sheet as a line for prompts. Locked traits are marked so models respect them."""
    bits = [f"{ch['name']}"]
    if ch.get("description"):
        bits.append(ch["description"])
    if ch.get("personality"):
        bits.append(f"personality: {ch['personality']}")
    if ch.get("goal"):
        bits.append(f"wants: {ch['goal']}")
    locked = [f"{k.replace('_', ' ')}: {v['value']}" for k, v in (ch.get("traits") or {}).items()]
    if locked:
        bits.append("LOCKED FACTS (never contradict): " + "; ".join(locked))
    return " - ".join(bits)


def mentioned(cast, texts):
    """Cast members named in these texts, most recently mentioned first."""
    seen = []
    for text in reversed(texts):
        for ch in cast:
            if re.search(rf"\b{re.escape(ch['name'].split()[0])}\b", text) and ch["name"] not in seen:
                seen.append(ch["name"])
    return [ch for name in seen for ch in cast if ch["name"] == name]


def is_speech(line, name):
    """Guardrail: is this something a person SAYS, rather than narration about them?
    Small models often write "Sam's eyes widened as..." when asked for Sam's words."""
    line = line.strip().strip('"“”')
    if len(line.split()) < 2 or len(line) > 240:
        return False
    first = name.split()[0]
    if re.match(rf"^{re.escape(first)}('s)?\b", line):          # starts by talking ABOUT the speaker
        return False
    if re.search(r"\b(his|her) (eyes|brow|voice|gaze|face)\b", line, re.I):  # narration tell-tales
        return False
    return True


def compose_scene(turns):
    """[(name, line, action)] -> a dialogue passage: '"Line," Sam said, folding his arms.'"""
    out = []
    for name, line, action in turns:
        line = line.strip().strip('"“”').strip()
        if not line:
            continue
        if line.endswith("."):  # "Stay behind me," Mark said - a comma, not a full stop, before the tag
            line = line[:-1] + ","
        action = action.strip().rstrip(".")
        if action:
            action = action[0].lower() + action[1:]
        out.append(f'"{line}" {name} said' + (f", {action}." if action else "."))
    return " ".join(out)
