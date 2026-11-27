#!/usr/bin/env bash
# Start or stop ONE character's own agent by hand (phase 2, part 2), from persona-template.yaml.
#   bash k8s/persona.sh start <story id> <character id> "<name>"
#   bash k8s/persona.sh stop  <character id>
#   bash k8s/persona.sh list
set -euo pipefail
cd "$(dirname "$0")"
k="microk8s kubectl -n storycloud-personas"

case "${1:-}" in
  start)
    story=$2 char=$3 name=$4
    [[ "$story$char" =~ ^[0-9]+$ ]] || { echo "story and character ids must be numbers"; exit 1; }
    name=${name//[\"\/&\\]/}   # goes into sed and a quoted YAML string: drop " / & \
    sed -e "s/__STORY_ID__/$story/g" -e "s/__CHAR_ID__/$char/g" -e "s/__CHAR_NAME__/$name/g" \
      persona-template.yaml | $k apply -f -
    $k rollout status deploy/persona-"$char" --timeout=120s ;;
  stop)
    $k delete deploy/persona-"$2" ;;
  list)
    $k get deploy,pods -l app=persona -L storycloud/story,storycloud/character ;;
  *)
    sed -n 2,5p "$0"; exit 1 ;;
esac
