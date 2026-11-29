"""Compare models on a STORY-SIZED prompt (premise + recent passages, like a real write job).
Measures what a round actually waits for: reading the prompt + generating the passage.
  python tools/model_bench.py http://127.0.0.1:11500 llama3.2:1b gemma3:1b ...
Run against a CPU-only Ollama limited to 2 cores to approximate one 2-vCPU cloud VM (Google Cloud e2-standard-2; the Azure B2s_v2 used before)."""
import json
import sys
import urllib.request

URL, MODELS = sys.argv[1], sys.argv[2:]
SYSTEM = ("You are the plot agent in a team of writers. Write the NEXT passage of the story: 3-5 sentences, "
          "move the plot forward, keep the characters consistent. Reply with the passage only.")
PROMPT = """Premise: A night guard at a museum notices that one painting changes a little every night.
Characters:
- Mara Quinn: the night guard, 34, careful, keeps a notebook of everything.
- Mr Hale: the curator, impatient, dismisses her reports.
Most recent passages:
Mara Quinn had walked the east gallery every night for six years, and she knew every crack in its marble floor. Tonight the portrait of the drowned admiral looked wrong: his hand, which had always rested on a globe, now pointed at the door.
She photographed it, checked the timestamp, and wrote the time in her notebook: 02:14. In the morning she showed the photo to Mr Hale, who only sighed and said the lighting at night played tricks on tired eyes.
"Then explain why the globe is gone," Mara said, holding up two photographs side by side. Hale looked for a long moment and said nothing at all.
Write the next passage."""


def call(model, think_off):
    body = {"model": model, "system": SYSTEM, "prompt": PROMPT, "stream": False,
            "options": {"num_predict": 150, "seed": 1, "num_ctx": 2048, "temperature": 0.8}}
    if think_off:
        body["think"] = False  # Qwen 3 "thinks" before answering unless told not to
    req = urllib.request.Request(f"{URL}/api/generate", json.dumps(body).encode(), {"content-type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=900))


for model in MODELS:
    think_off = model.startswith("qwen3")
    call(model, think_off)  # warm-up: load the model into memory (not measured)
    runs = [call(model, think_off) for _ in range(2)]
    gen = sum(r["eval_count"] for r in runs) / sum(r["eval_duration"] for r in runs) * 1e9
    prompt_s = sum(r["prompt_eval_duration"] for r in runs) / len(runs) / 1e9
    total = sum(r["total_duration"] for r in runs) / len(runs) / 1e9
    print(f"\n=== {model}: generate {gen:.1f} tok/s | read prompt {prompt_s:.1f} s | one write job {total:.1f} s")
    print("   " + runs[-1]["response"].strip().replace("\n", " ")[:330])
