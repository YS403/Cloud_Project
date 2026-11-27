"""The ONE place agents talk to a language model. Agents don't know or care which one.

Providers (LLM_PROVIDER):
  mock    placeholder text after a short delay: fast tests, and load tests of the system itself
  ollama  open models served by Ollama (POST /api/generate, streamed)
  openai  any OpenAI-compatible server (POST /v1/chat/completions): vLLM, llama.cpp server,
          LM Studio, or a hosted API. This is how a different serving stack plugs in later.

Settings (environment variables, one set per agent type, so each type can use its own model):
  LLM_PROVIDER   mock | ollama | openai           (LLM_MODE is still accepted, for step 2)
  LLM_MODEL      e.g. llama3.2:1b, qwen2.5:1.5b
  LLM_URL        e.g. http://ollama:11434        (the service NAME; DNS spreads load over copies)
  LLM_API_KEY    only for openai-compatible servers that need one
  LLM_NUM_CTX    context window in tokens (smaller = less RAM)
  LLM_TIMEOUT    seconds before giving up on one call
"""
import json
import os
import random
import time
import urllib.request

PROVIDER = os.getenv("LLM_PROVIDER") or os.getenv("LLM_MODE", "mock")
MODEL = os.getenv("LLM_MODEL", "llama3.2:1b")
URL = os.getenv("LLM_URL", "http://ollama:11434").rstrip("/")
API_KEY = os.getenv("LLM_API_KEY", "")
NUM_CTX = int(os.getenv("LLM_NUM_CTX", "2048"))
TIMEOUT = float(os.getenv("LLM_TIMEOUT", "180"))
MOCK_DELAY = float(os.getenv("MOCK_DELAY", "1.5"))

# figures from the last call, for heartbeats and logs (performance evaluation)
last = {"tokens": 0, "tok_per_s": None, "gen_seconds": None}  # gen_seconds: time spent generating


def label():
    return "mock" if PROVIDER == "mock" else f"{PROVIDER}:{MODEL}"


def generate(system, prompt, mock, max_tokens=150, temperature=0.8, on_text=None, json_mode=False):
    """Return the model's full reply.

    mock       function giving the placeholder reply (used when LLM_PROVIDER=mock)
    on_text    optional callback, called with the reply-so-far while it is being written
               (that's what feeds the live drafts in the browser)
    json_mode  True: only valid JSON. A dict: a JSON SCHEMA the reply must match exactly
               (constrained decoding - the model cannot produce anything else, not even too much)
    """
    if PROVIDER == "mock":
        return _mock(mock(), on_text)
    if PROVIDER == "ollama":
        return _ollama(system, prompt, max_tokens, temperature, on_text, json_mode)
    if PROVIDER == "openai":
        return _openai(system, prompt, max_tokens, temperature, on_text, json_mode)
    raise ValueError(f"unknown LLM_PROVIDER {PROVIDER!r}")


def _post(path, body, headers=None):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def _mock(text, on_text):
    words = text.split()
    pause = random.uniform(0.5, 1.5) * MOCK_DELAY / max(len(words), 1)
    for i in range(len(words)):  # "type" it out word by word, so drafts work in mock mode too
        time.sleep(pause)
        if on_text:
            on_text(" ".join(words[: i + 1]))
    last.update(tokens=len(words), tok_per_s=None, gen_seconds=None)
    return text


def _ollama(system, prompt, max_tokens, temperature, on_text, json_mode=False):
    body = {"model": MODEL, "system": system, "prompt": prompt, "stream": True,
            "options": {"num_predict": max_tokens, "temperature": temperature, "num_ctx": NUM_CTX}}
    if json_mode:
        body["format"] = json_mode if isinstance(json_mode, dict) else "json"
    text = ""
    with _post("/api/generate", body) as resp:
        for line in resp:  # streaming: one JSON object per line, a few tokens each
            if not line.strip():
                continue
            chunk = json.loads(line)
            if chunk.get("error"):
                raise RuntimeError(chunk["error"])
            text += chunk.get("response", "")
            if on_text and chunk.get("response"):
                on_text(text)
            if chunk.get("done"):
                n, ns = chunk.get("eval_count", 0), chunk.get("eval_duration", 0)
                last.update(tokens=n, tok_per_s=round(n / (ns / 1e9), 1) if ns else None, gen_seconds=ns / 1e9 if ns else None)
    return text.strip()


def _openai(system, prompt, max_tokens, temperature, on_text, json_mode=False):
    body = {"model": MODEL, "max_tokens": max_tokens, "temperature": temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    if isinstance(json_mode, dict):
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": json_mode}}
    elif json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
    started = time.time()
    with _post("/v1/chat/completions", body, headers) as resp:
        data = json.loads(resp.read())
    text = data["choices"][0]["message"]["content"].strip()
    n = data.get("usage", {}).get("completion_tokens", 0)
    elapsed = time.time() - started
    last.update(tokens=n, tok_per_s=round(n / elapsed, 1) if n else None, gen_seconds=elapsed if n else None)
    if on_text:
        on_text(text)
    return text
