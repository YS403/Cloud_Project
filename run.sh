#!/usr/bin/env bash
# StoryCloud - run it on your own machine (macOS, Linux, or Git Bash on Windows).
#
#   ./run.sh            start everything and open the app      (same as: ./run.sh start)
#   (with an NVIDIA GPU it ASKS whether to use it; GPU=1 ./run.sh = yes, GPU=0 ./run.sh = no, without asking)
#   ./run.sh mock       start with the FAKE model (fast, no 0.8 GB download, placeholder text)
#   ./run.sh stop       stop everything (your stories are kept)
#   ./run.sh status     show what is running
#   ./run.sh logs       follow the agents' logs (Ctrl+C to leave)
#   ./run.sh reset      stop and DELETE all data (stories, model download) - asks first
#
# Needs: Docker Desktop (or Docker Engine + Compose v2), about 6 GB free RAM, 5 GB disk.
set -e
cd "$(dirname "$0")"
URL="http://localhost:8080"
Y='\033[1;33m'; G='\033[1;32m'; R='\033[1;31m'; N='\033[0m'
say() { echo -e "${Y}==${N} $*"; }

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo -e "${R}Docker is not installed.${N} Install Docker Desktop: https://www.docker.com/products/docker-desktop/"; exit 1
  fi
  if ! docker info >/dev/null 2>&1; then
    echo -e "${R}Docker is installed but not running.${N} Start Docker Desktop, wait until it says 'running', then try again."; exit 1
  fi
}

make_env() {
  if [ ! -f .env ]; then
    say "first run: creating .env (settings + a random database password)"
    cp .env.example .env
    pass=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24)
    sed -i.bak "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$pass/" .env && rm -f .env.bak
  fi
}

set_var() {  # set_var NAME VALUE in .env (Compose reads .env, so plain `docker compose` sees it too)
  if grep -q "^$1=" .env; then
    sed -i.bak "s#^$1=.*#$1=$2#" .env && rm -f .env.bak
  else
    echo "$1=$2" >> .env
  fi
}
set_mode() { set_var LLM_PROVIDER "$1"; }  # $1 = ollama | mock

use_gpu() {  # add docker-compose.gpu.yml when this PC has a working NVIDIA GPU AND its owner agrees
  # GPU=1: use it without asking; GPU=0: never use it; unset: ask (no terminal, e.g. CI: use it)
  set_var COMPOSE_PATH_SEPARATOR ":"
  if [ "${GPU:-ask}" != 0 ] && command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
    name=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)
    answer=y
    if [ "${GPU:-ask}" = ask ] && [ -t 0 ]; then
      read -r -p "NVIDIA GPU found ($name). Use it for the AI model? [Y/n] " answer || answer=y
    fi
    case "$answer" in
      [nN]*)
        say "GPU not used (your choice): the model runs on the CPU"
        set_var COMPOSE_FILE "docker-compose.yml" ;;
      *)
        say "NVIDIA GPU found ($name): the model runs on it"
        set_var COMPOSE_FILE "docker-compose.yml:docker-compose.gpu.yml" ;;
    esac
  else
    say "no NVIDIA GPU (or GPU=0): the model runs on the CPU"
    set_var COMPOSE_FILE "docker-compose.yml"
  fi
}

open_browser() {
  if command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$URL" || true
  elif command -v open >/dev/null 2>&1; then open "$URL"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || true
  fi
}

start() {  # $1 = ollama | mock
  need_docker; make_env; set_mode "$1"
  [ "$1" = ollama ] && use_gpu
  if [ "$1" = ollama ]; then
    say "starting StoryCloud with the real AI model (first time: builds images + downloads ~0.8 GB, allow 5-15 min)"
  else
    say "starting StoryCloud in MOCK mode (no real model: agents write placeholder text, but everything else is real)"
  fi
  docker compose up -d --build --scale api=2
  say "waiting for the app to answer at $URL ..."
  for i in $(seq 1 120); do
    if curl -s -o /dev/null -w '%{http_code}' "$URL" 2>/dev/null | grep -q 200; then break; fi
    sleep 3
  done
  echo
  echo -e "${G}StoryCloud is running:${N} $URL"
  echo "  1. Pick a nickname (top right), start a story on the home page."
  echo "  2. Watch each agent work in its own box; talk to them in the chat"
  echo "     (e.g. 'Sam is 6ft tall', 'Next, the lights go out', 'Who is Mark?')."
  echo "  3. Stop with:  ./run.sh stop"
  open_browser
}

case "${1:-start}" in
  start)  start ollama ;;
  mock)   start mock ;;
  stop)   need_docker; say "stopping (data is kept)"; docker compose stop; echo -e "${G}stopped.${N} Start again with ./run.sh" ;;
  status) need_docker; docker compose ps --format 'table {{.Service}}\t{{.Status}}' ;;
  logs)   need_docker; docker compose logs -f --tail 20 orchestrator plot-agent critic-agent host-agent persona-agent ;;
  reset)  need_docker
          read -rp "This DELETES every story and the downloaded model. Type yes to continue: " ok
          [ "$ok" = yes ] && docker compose down -v && echo -e "${G}all data deleted.${N}" || echo "cancelled" ;;
  *)      sed -n '2,12p' "$0" ;;
esac
