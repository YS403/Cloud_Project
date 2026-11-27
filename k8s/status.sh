#!/usr/bin/env bash
# Show everything StoryCloud has in the cluster:  bash k8s/status.sh
export PATH=$PATH:/snap/bin
microk8s kubectl -n storycloud get pods,jobs,pvc,svc,ingress -o wide 2>/dev/null
