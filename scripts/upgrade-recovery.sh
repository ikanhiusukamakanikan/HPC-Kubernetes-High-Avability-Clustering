#!/usr/bin/env bash
# Memasang fitur recovery pada cluster existing melalui container dan PV yang sama.
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
[[ "${1:-}" == --yes ]] || fail 'Upgrade me-rollout NFS dan dapat menghentikan head sementara. Jalankan pada jadwal pemeliharaan dengan --yes.'
bash "$ROOT/scripts/check.sh"
sudo -v
test -s "$KUBECONFIG" || fail 'Kubeconfig cluster existing tidak ditemukan.'
k wait --for=condition=Ready nodes --all --timeout=180s
[[ "$(k get nodes -l hpc.local/role=compute -o name | wc -l)" -eq 3 ]] || fail 'Diperlukan tiga compute node.'
[[ "$(k get nodes -l hpc.local/role=head -o name | wc -l)" -eq 1 ]] || fail 'Diperlukan satu head node.'
[[ "$(k get pv "$CLUSTER_NAME-shared" -o jsonpath='{.spec.nfs.server}')" != "" ]] || fail 'PV NFS existing tidak ditemukan.'
docker build -t hpc-compute:checkpoint-v1 "$ROOT/images/compute"
kind load docker-image --name "$CLUSTER_NAME" hpc-compute:checkpoint-v1
export HEAD_IP
HEAD_IP="$(k get pv "$CLUSTER_NAME-shared" -o jsonpath='{.spec.nfs.server}')"
# Hanya konfigurasi dan deployment Ganesha perlu diperbarui. PVC, PV, dan antrean tidak diterapkan ulang.
render "$ROOT/deploy/storage.yaml.tmpl" | python3 -c '
import sys, yaml
yaml.safe_dump_all((d for d in yaml.safe_load_all(sys.stdin)
                    if d["kind"] in ("ConfigMap", "Deployment")), sys.stdout, sort_keys=False)
' > "$ROOT/.runtime/storage-recovery.yaml"
k apply -f "$ROOT/.runtime/storage-recovery.yaml"
k -n hpc-system rollout status deployment/nfs --timeout=180s
bash "$ROOT/scripts/setup-ssh.sh" --client-only
bash "$ROOT/scripts/head-recovery.sh" install
echo 'Upgrade selesai. Job baru otomatis memakai checkpoint.'
