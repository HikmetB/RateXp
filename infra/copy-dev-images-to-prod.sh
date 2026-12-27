#!/usr/bin/env bash
# Give prod the images that you tested on dev, with no rebuild: prod then runs the same bytes.
# Dev and prod run on the AKS cluster and pull from one registry. For each named image, the
# script writes the tag that infra/k8s/overlays/dev/kustomization.yaml names into
# infra/k8s/overlays/prod/kustomization.yaml, applies the prod overlay and waits for core and the
# app to roll out. The CronJobs (the seeder, and the retention, which runs core's image) take
# the new image at their next run. The script prints each tag that prod ran before, which is
# the rollback.
#
#   infra/copy-dev-images-to-prod.sh core app seeder
#
# Needs kubectl with the credentials of the cluster (KUBECONFIG=~/.kube/ratexp-aks) and the
# two env files of the prod overlay (docs/custom-deploy.md, Kubernetes). The Dynatrace
# dashboard and the RateXp Dynatrace app are no images; docs/custom-deploy.md (Dev
# environment) tells how they go to prod.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
DEV=$ROOT/infra/k8s/overlays/dev/kustomization.yaml
PROD=$ROOT/infra/k8s/overlays/prod/kustomization.yaml
NAMESPACE=ratexp-prod

usage() {
  echo "usage: $0 <image>... (core, app, seeder)" >&2
  exit 2
}

# The newTag of an image in the images list of an overlay.
tag_in() {
  awk -v name="$1" '$1 == "-" && $2 == "name:" { found = ($3 == name) }
    found && $1 == "newTag:" { print $2; exit }' "$2"
}

# Write a newTag for an image in the prod overlay.
set_prod_tag() {
  awk -v name="$1" -v tag="$2" '$1 == "-" && $2 == "name:" { found = ($3 == name) }
    found && $1 == "newTag:" { sub(/newTag: .*/, "newTag: " tag); found = 0 }
    { print }' "$PROD" > "$PROD.tmp"
  mv "$PROD.tmp" "$PROD"
}

# Check every name and every tag before the first change, so a typo changes nothing.
[[ $# -gt 0 ]] || usage
for image in "$@"; do
  case $image in
    core | app | seeder) ;;
    *) usage ;;
  esac
  [[ -n $(tag_in "$image" "$DEV") ]] || { echo "$image: no newTag in $DEV" >&2; exit 1; }
  [[ -n $(tag_in "$image" "$PROD") ]] || { echo "$image: no newTag in $PROD" >&2; exit 1; }
done

for image in "$@"; do
  before=$(tag_in "$image" "$PROD")
  after=$(tag_in "$image" "$DEV")
  set_prod_tag "$image" "$after"
  echo "$image: prod $before -> $after. To roll back, write $before as its newTag in" \
    "infra/k8s/overlays/prod/kustomization.yaml and run kubectl apply -k infra/k8s/overlays/prod."
done

kubectl apply -k "$ROOT/infra/k8s/overlays/prod"
for image in "$@"; do
  case $image in
    core | app) kubectl -n "$NAMESPACE" rollout status "deployment/$image" --timeout=10m ;;
  esac
done
