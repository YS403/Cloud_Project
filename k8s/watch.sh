#!/usr/bin/env bash
# Live view of the StoryCloud pods. KEEP THIS WINDOW OPEN while using the local cluster:
# WSL switches Ubuntu off (and MicroK8s with it) when no terminal is attached to it.
export PATH=$PATH:/snap/bin
microk8s status --wait-ready >/dev/null
echo "App: http://$(hostname -I | awk '{print $1}')   (Ubuntu's address; keep this window open)"
echo
microk8s kubectl -n storycloud get pods -o wide --watch
