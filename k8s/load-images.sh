#!/usr/bin/env bash
# Build our two images with Docker and load them into MicroK8s' container runtime (containerd).
# Run from Git Bash on Windows, in the project folder (needs Docker Desktop + MicroK8s running):
#   bash k8s/load-images.sh
#
# Why: Kubernetes doesn't use Docker's image store. On ONE node we can import images directly;
# on the 3-node Google Cloud cluster every node needs them (see docs/steps/08-gcp-terraform.md).
set -e
cd "$(dirname "$0")/.."
WIN_TMP="$(cygpath -w "$TEMP")"                              # e.g. C:\Users\you\AppData\Local\Temp
WSL_TMP="/mnt/$(echo "${WIN_TMP:0:1}" | tr 'A-Z' 'a-z')$(echo "${WIN_TMP:2}" | tr '\\' '/')"

echo "== building images"
docker compose build orchestrator web
for img in storycloud:dev storycloud-web:dev; do
  file="${img%%:*}.tar"
  echo "== exporting $img"
  docker save -o "$TEMP/$file" "$img"
  echo "== importing $img into microk8s (containerd)"
  MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu-24.04 -- /snap/bin/microk8s ctr image import --platform linux/amd64 "$WSL_TMP/$file"
  rm -f "$TEMP/$file"
done
echo "== images now in microk8s:"
MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu-24.04 -- /snap/bin/microk8s ctr images ls -q | grep storycloud
