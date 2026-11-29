"""The persona-controller (phase 2, part 3): one agent pod per character, kept in step with the stories.

A RECONCILIATION LOOP, the same idea Kubernetes' own controllers use. Every few seconds:
  1. DESIRED: every character of every running or paused story (PostgreSQL), up to MAX_PERSONAS
  2. ACTUAL:  the persona Deployments in the storycloud-personas namespace (Kubernetes API)
  3. FIX THE DIFFERENCE:
       missing                    -> create its Deployment
       story paused               -> scale it to 0 (quick to resume, the Deployment is kept)
       story running again        -> scale it back to 1
       story finished or deleted  -> delete the Deployment
  4. CLEAN UP: delete a character's own Redis queue once no Deployment and no live pod use it

Comparing desired with actual each time (instead of reacting to events) means a crash, a restart
or a missed event fixes itself on the next pass. The orchestrator needs no Kubernetes
permissions at all: it routes by heartbeats and falls back to the shared persona pool.

Permissions (k8s/40-personas-rbac.yaml): this pod's ServiceAccount may manage Deployments in
storycloud-personas only. It talks to the Kubernetes REST API directly with that account's token;
k8s/persona-template.yaml is the same Deployment, for starting one by hand.
"""
import json
import os
import ssl
import time
import urllib.error
import urllib.request

from . import common as c
from . import store

NAMESPACE = os.getenv("PERSONA_NAMESPACE", "storycloud-personas")
MAX_PERSONAS = int(os.getenv("MAX_PERSONAS", "6"))   # the namespace quota allows 8 pods: room for a rollout
EVERY = float(os.getenv("RECONCILE_EVERY", "10"))
IMAGE = os.getenv("PERSONA_IMAGE", "storycloud:dev")
PULL = os.getenv("PERSONA_PULL_POLICY", "Never")      # images are imported into the node (a registry on the Google Cloud cluster)

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
API = "https://kubernetes.default.svc"
DEPLOYMENTS = f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments"


# ---- a tiny Kubernetes API client (standard library only) ----------------------------------

def kube(method, path, body=None, content_type="application/json"):
    with open(f"{SA}/token") as f:  # re-read: Kubernetes rotates the token
        token = f.read().strip()
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": content_type})
    ctx = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    with urllib.request.urlopen(req, context=ctx, timeout=10) as resp:
        return json.loads(resp.read() or b"{}")


def deployment(story_id, char_id, name):
    """One character's agent: the same as k8s/persona-template.yaml."""
    labels = {"app": "persona", "storycloud/story": str(story_id), "storycloud/character": str(char_id)}
    env = [{"name": "PERSONA_ID", "value": str(char_id)},
           {"name": "PERSONA_NAME", "value": name},
           {"name": "PERSONA_STORY", "value": str(story_id)},
           {"name": "LLM_MODEL", "valueFrom": {"configMapKeyRef": {"name": "persona-config", "key": "PERSONA_MODEL"}}},
           {"name": "POD_NAME", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}},
           {"name": "NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}]
    alive = "test $(( $(date +%s) - $(stat -c %Y /tmp/alive) )) -lt 300"
    return {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": f"persona-{char_id}", "namespace": NAMESPACE, "labels": labels},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "persona", "storycloud/character": str(char_id)}},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "automountServiceAccountToken": False,   # persona pods get no API access
                    "terminationGracePeriodSeconds": 30,
                    # a dead node: move this character's pod after 30 s, not the default 5 minutes
                    "tolerations": [{"key": k, "operator": "Exists", "effect": "NoExecute", "tolerationSeconds": 30}
                                    for k in ("node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable")],
                    "containers": [{
                        "name": "agent", "image": IMAGE, "imagePullPolicy": PULL,
                        "command": ["python", "-m", "app.agent"],
                        "envFrom": [{"configMapRef": {"name": "persona-config"}}],  # no database password
                        "env": env,
                        "livenessProbe": {"exec": {"command": ["sh", "-c", alive]},
                                          "initialDelaySeconds": 30, "periodSeconds": 30},
                        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"},
                                      "limits": {"memory": "256Mi"}},
                    }],
                },
            },
        },
    }


# ---- desired and actual ------------------------------------------------------------------------

def desired(db):
    """{character id: (story id, name, wanted replicas)}: running stories first, oldest first."""
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT ch.id, ch.story_id, ch.name, s.status FROM characters ch JOIN stories s ON s.id = ch.story_id "
            "WHERE s.status IN ('running', 'paused') ORDER BY s.status = 'running' DESC, s.id, ch.id LIMIT %s",
            (MAX_PERSONAS,)).fetchall()
    return {str(cid): (sid, name, 1 if status == "running" else 0) for cid, sid, name, status in rows}


def actual():
    """{character id: (deployment name, replicas)} for every persona Deployment."""
    items = kube("GET", f"{DEPLOYMENTS}?labelSelector=app%3Dpersona")["items"]
    return {d["metadata"]["labels"]["storycloud/character"]: (d["metadata"]["name"], d["spec"]["replicas"])
            for d in items}


# ---- one pass ----------------------------------------------------------------------------------

def reconcile(r, db):
    want, have = desired(db), actual()
    for cid, (sid, name, replicas) in want.items():
        if cid not in have:
            body = deployment(sid, cid, name)
            body["spec"]["replicas"] = replicas
            kube("POST", DEPLOYMENTS, body)
            print(f"+ persona-{cid}: {name} (story {sid}){'' if replicas else ', paused'}", flush=True)
        elif have[cid][1] != replicas:
            kube("PATCH", f"{DEPLOYMENTS}/{have[cid][0]}", {"spec": {"replicas": replicas}},
                 "application/merge-patch+json")
            print(f"~ persona-{cid}: {name} {'resumed' if replicas else 'paused (scaled to 0)'}", flush=True)
    for cid, (dep, _) in have.items():
        if cid not in want:
            kube("DELETE", f"{DEPLOYMENTS}/{dep}")  # the pod hands its unstarted jobs back as it stops
            print(f"- {dep}: story finished (or over the limit of {MAX_PERSONAS})", flush=True)
    # a character's own queue is only needed while something can read it
    live = {str(a.get("character_id")) for a in map(json.loads, filter(None, (r.get(k) for k in r.scan_iter("agent:*"))))}
    for key in r.scan_iter("jobs:persona:*"):
        cid = key.rsplit(":", 1)[1]
        if cid not in want and cid not in have and cid not in live:
            r.delete(key)
            print(f"  removed the queue {key} (nobody serves it any more)", flush=True)


def main():
    r = c.connect_redis()
    db = store.pool()
    print(f"persona-controller started: namespace {NAMESPACE}, at most {MAX_PERSONAS} characters, "
          f"every {EVERY:g} s", flush=True)
    while True:
        try:
            reconcile(r, db)
            c.alive()  # only after a SUCCESSFUL pass: if it keeps failing, Kubernetes restarts it
        except urllib.error.HTTPError as e:
            print(f"kubernetes said {e.code}: {e.read()[:300]!r}", flush=True)
        except Exception as e:
            print(f"reconcile failed: {e!r}", flush=True)
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
