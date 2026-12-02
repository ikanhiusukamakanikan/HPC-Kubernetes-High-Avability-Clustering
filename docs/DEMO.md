# Panduan demo langsung

Dokumen ini adalah skrip presentasi singkat untuk menunjukkan alur aplikasi dan skenario pemulihan. Jalankan dari root repository pada terminal Linux/WSL. Instalasi dependensi dan penjelasan konfigurasi lengkap tetap berada di [PANDUAN.md](PANDUAN.md).

## Yang dibuktikan

| # | Klaim | Yang dilihat audiens | Perkiraan waktu |
|---|---|---|---|
| 1 | Cluster sehat | Satu head dan tiga worker `Ready` | 1 menit |
| 2 | Job berjalan dari awal sampai akhir | Submit, antrean, Pod, dan hasil terverifikasi | 1 menit |
| 3 | Job melanjutkan komputasi setelah worker mati | Checkpoint di NFS, Pod pengganti pada worker sehat, dan hasil sama dengan baseline | 3 sampai 4 menit |
| 4 | Head pulih otomatis | Head berhenti, watchdog memulai container yang sama, dan SSH kembali menerima Job | 1 sampai 3 menit |
| 5 | Bukti eksperimen dapat ditinjau | Ringkasan historis serta metrik recovery jika suite baru sudah dijalankan | 1 menit |

## Persiapan

Jika cluster belum dibuat:

```bash
bash scripts/check.sh
bash scripts/setup.sh
bash tests/smoke.sh
```

Baris terakhir smoke test yang diharapkan:

```text
Smoke test lulus: hasil prima 1..1000 = 168 tersimpan melalui NFS.
```

Jika cluster dibuat sebelum fitur recovery tersedia, ikuti [panduan upgrade](PANDUAN.md#upgrade-cluster-existing). Gunakan cluster lab yang sedang tidak dipakai karena demo menghentikan worker dan head. Contoh berikut memakai konfigurasi default. Sesuaikan variabel dengan `config/cluster.env` dan gunakan private key yang sesuai dengan `SSH_PUBLIC_KEY`.

```bash
export KUBECONFIG="$PWD/.runtime/kubeconfig"
export CLUSTER_NAME=hpc
SHARED_DIR="$PWD/data/shared"
SSH_KEY="$HOME/.ssh/hpc_lab"
SSH_PORT=2222
HEAD="${CLUSTER_NAME}-control-plane"
k() { kubectl --context "kind-$CLUSTER_NAME" --request-timeout=5s "$@"; }
DEMO_RUN="results/demo-$(date -u +%Y%m%dT%H%M%SZ)"
printf '%s\n' "$DEMO_RUN" > .runtime/demo-run-path
echo "Bukti demo: $DEMO_RUN"
```

Di Panel A, tambahkan fungsi berikut untuk menunggu bukti checkpoint yang sudah ditulis ke NFS sebelum menginjeksikan kegagalan. Fungsi mencetak nama Pod jika checkpoint teramati dalam 180 percobaan.

```bash
checkpoint_pod() {
  local job="$1" pods pod uid i
  for ((i=0; i<180; i++)); do
    pods=$(k -n hpc get pods -l "hpc.local/job=$job" --field-selector=status.phase=Running \
      -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}') || return 1
    pod=${pods%%$'\n'*}
    if [[ -n "$pod" ]]; then
      uid=$(k -n hpc get pod "$pod" -o jsonpath='{.metadata.uid}') || return 1
      if grep -q '"event": "checkpoint"' "$SHARED_DIR/output/$job/$uid/events.jsonl" 2>/dev/null; then
        printf '%s\n' "$pod"
        return 0
      fi
    fi
    sleep 1
  done
  echo "Checkpoint belum teramati untuk $job. Periksa status Job dan NFS." >&2
  return 1
}
```

## Tata letak terminal

- **Panel A:** perintah utama.
- **Panel B:** perubahan Pod dan node.
- **Panel C:** collector bukti; boleh dilewati bila hanya melakukan presentasi singkat.

Di Panel B:

```bash
export KUBECONFIG="$PWD/.runtime/kubeconfig"
export CLUSTER_NAME=hpc
watch -n 2 'docker inspect --format "{{.Name}} {{.State.Status}}" "${CLUSTER_NAME}-control-plane"; kubectl --context "kind-$CLUSTER_NAME" --request-timeout=3s -n hpc get pods -o wide; kubectl --context "kind-$CLUSTER_NAME" --request-timeout=3s get nodes'
```

Di Panel C, bila ingin merekam demo:

```bash
export KUBECONFIG="$PWD/.runtime/kubeconfig"
bash scripts/collect.sh "$(cat .runtime/demo-run-path)"
```

Biarkan collector berjalan sampai demo selesai. Saat API terputus, collector melewatkan snapshot dan melanjutkan setelah API pulih.

## Langkah 1: tunjukkan kesehatan cluster

Di Panel A:

```bash
k get nodes -o wide
k -n kueue-system get pods
k -n hpc-system get pods
k -n hpc get pvc
systemctl is-active "hpc-head-recovery-$CLUSTER_NAME.service"
bash scripts/head-recovery.sh probe
ssh -i "$SSH_KEY" -p "$SSH_PORT" hpc@127.0.0.1 'hpc queue'
```

Yang harus terlihat:

- `hpc-control-plane` dan tiga worker berstatus `Ready`.
- Controller Kueue dan NFS berstatus `Running`.
- PVC `shared` berstatus `Bound`.
- Unit watchdog berstatus `active` dan probe menampilkan `"healthy": true`.
- SSH berhasil menampilkan antrean sebelum injeksi.

## Langkah 2: submit satu Job

```bash
JOB=$(bash scripts/hpc.sh submit --seconds 15 --limit 50000 --checkpoint-interval 0)
echo "$JOB"
bash scripts/hpc.sh queue
bash scripts/hpc.sh status
```

Output akan menampilkan nama Job, Workload pada antrean Kueue, dan Pod pada salah satu compute worker. Nama Job dan Pod dibuat dinamis, misalnya:

```text
prime-20261118143000-a1b2c3
```

## Langkah 3: tunggu dan tampilkan hasil

```bash
bash scripts/hpc.sh wait "$JOB" --timeout 900
bash scripts/hpc.sh result "$JOB"
```

Output penting:

```text
prime-... Complete
```

Hasil JSON harus memuat:

```json
{
  "status": "Succeeded",
  "prime_count": 5133,
  "expected_count": 5133,
  "verified": true
}
```

Simpan nama Job ini sebagai baseline untuk membandingkan hasil pemulihan.

## Langkah 4: simpan checkpoint dan hentikan worker

Gunakan input prima yang sama seperti baseline. Interval tiga detik memberi waktu bagi Pod untuk menulis state sebelum worker dihentikan.

```bash
RECOVERY_JOB=$(bash scripts/hpc.sh submit --limit 50000 --seconds 45 --checkpoint-interval 3)
RECOVERY_JOB_UID=$(k -n hpc get job "$RECOVERY_JOB" -o jsonpath='{.metadata.uid}')
if OLD_POD=$(checkpoint_pod "$RECOVERY_JOB") &&
   OLD_POD_UID=$(k -n hpc get pod "$OLD_POD" -o jsonpath='{.metadata.uid}') &&
   NODE=$(k -n hpc get pod "$OLD_POD" -o jsonpath='{.spec.nodeName}') &&
   grep -m 1 '"event": "checkpoint"' "$SHARED_DIR/output/$RECOVERY_JOB/$OLD_POD_UID/events.jsonl"; then
  echo "Job $RECOVERY_JOB, Pod $OLD_POD, worker $NODE"
  bash scripts/fail-worker.sh "$NODE" "$DEMO_RUN"
fi
```

Tunjukkan nilai `units` pada event `checkpoint`. Berkas snapshot berada di `$SHARED_DIR/checkpoints/<job-uid>/<pod-uid>/`. Jika event belum muncul, periksa status Job sebelum melanjutkan ke injeksi.

Output penghentian:

```text
Worker berhenti. Jangan start kembali sebelum pekerjaan pengganti berhasil.
```

Di Panel B, jelaskan alur yang terlihat:

1. Worker yang menjalankan Job berubah menjadi `NotReady`.
2. Pod awal berhenti atau tertahan `Terminating`.
3. Kueue menandai percobaan lama gagal setelah masa tunggu recovery.
4. Job controller membuat Pod baru pada worker yang sehat.
5. Nama Job tetap sama, tetapi nama Pod, UID, dan worker berubah.

Pada kampanye yang tersimpan, Pod pengganti mulai sekitar 142 sampai 147 detik setelah worker dimatikan. Nilai tersebut adalah hasil pengukuran, bukan SLA.

## Langkah 5: buktikan Pod melanjutkan checkpoint

```bash
bash scripts/hpc.sh wait "$RECOVERY_JOB" --timeout 900
bash scripts/hpc.sh result "$RECOVERY_JOB"
test "$(k -n hpc get job "$RECOVERY_JOB" -o jsonpath='{.metadata.uid}')" = "$RECOVERY_JOB_UID"
grep -H '"event": "resumed"' "$SHARED_DIR/output/$RECOVERY_JOB/"*/events.jsonl
```

Demo lulus bila:

- UID Job tetap sama dan hasil menunjukkan `node` berbeda dari `$NODE`.
- Event Pod pengganti menunjukkan `resumed_from` sama dengan `$OLD_POD_UID` dan `resumed_units` lebih besar dari 0.
- Job berakhir `Complete`. Hasil memuat `"verified": true` dan `prime_count: 5133`, sama dengan baseline.

Setelah Job selesai, hidupkan kembali worker lama:

```bash
bash scripts/restore-worker.sh "$NODE"
```

Output akhirnya akan menunjukkan node kembali `Ready`. Nyalakan kembali worker sebelum demo head.

## Langkah 6: buktikan head pulih otomatis

Mulai Job `sum-squares` dan catat identitas head serta Job. Tunggu bukti checkpoint di NFS. Head menyediakan API, SSH, dan NFS, sehingga gangguan singkat akan terlihat di Panel B.

```bash
HEAD_ID=$(docker inspect -f '{{.Id}}' "$HEAD")
HEAD_JOB=$(bash scripts/hpc.sh submit --workload sum-squares --limit 1000 --seconds 45 --checkpoint-interval 3)
HEAD_JOB_UID=$(k -n hpc get job "$HEAD_JOB" -o jsonpath='{.metadata.uid}')
WATCHDOG_LOG=".runtime/head-$CLUSTER_NAME.jsonl"
if [[ -n "$HEAD_ID" && -n "$HEAD_JOB_UID" && -r "$WATCHDOG_LOG" ]] &&
   ACTIVE_POD=$(checkpoint_pod "$HEAD_JOB") &&
   ACTIVE_POD_UID=$(k -n hpc get pod "$ACTIVE_POD" -o jsonpath='{.metadata.uid}') &&
   bash scripts/head-recovery.sh probe; then
  FIRST_LINE=$(( $(wc -l < "$WATCHDOG_LOG") + 1 ))
  docker stop --time 0 "$HEAD"
else
  echo 'Prasyarat head, checkpoint, atau log watchdog belum terpenuhi.'
fi
```

Setelah perintah stop berhasil, biarkan watchdog memulai head kembali. Tunggu event `healthy` baru dan tampilkan log sejak sebelum injeksi. Jika waktu tunggu habis, simpan log dan catat skenario gagal.

```bash
timeout 300 bash -c '
  until tail -n "+$2" "$1" | grep -q "\"event\": \"healthy\""; do sleep 2; done
' bash "$WATCHDOG_LOG" "$FIRST_LINE" &&
tail -n "+$FIRST_LINE" "$WATCHDOG_LOG"
```

Cari urutan `unhealthy`, `recovery_action` dengan target `container`, lalu `healthy`. Setelah pulih, periksa identitas dan kirim Job pendek lewat SSH untuk membuktikan kembali jalur SSH, Kueue, scheduler dan NFS.

```bash
test "$(docker inspect -f '{{.Id}}' "$HEAD")" = "$HEAD_ID" &&
test "$(k -n hpc get job "$HEAD_JOB" -o jsonpath='{.metadata.uid}')" = "$HEAD_JOB_UID" &&
grep -m 1 '"event": "checkpoint"' "$SHARED_DIR/output/$HEAD_JOB/$ACTIVE_POD_UID/events.jsonl"
bash scripts/hpc.sh wait "$HEAD_JOB" --timeout 300
bash scripts/hpc.sh result "$HEAD_JOB"

SSH_JOB=$(ssh -i "$SSH_KEY" -p "$SSH_PORT" hpc@127.0.0.1 \
  'hpc submit --workload sum-squares --limit 1000 --seconds 2')
bash scripts/hpc.sh wait "$SSH_JOB" --timeout 300
bash scripts/hpc.sh result "$SSH_JOB"
```

Kedua Job `sum-squares` harus `Complete` dengan `value: 333833500` dan `"verified": true`. Pod yang tetap berjalan selama pemulihan head dapat melanjutkan setelah I/O NFS tersedia kembali. Bukti resume pada Pod pengganti ditunjukkan di langkah 5.

### Opsional: kegagalan head dan worker dalam satu skenario

Suite otomatis memeriksa pemulihan head, identitas Job dan Workload pending, serta resume dari checkpoint pada worker sehat. Gunakan jika durasi demo memungkinkan.

```bash
HA_RUN="results/demo-combined-$(date -u +%Y%m%dT%H%M%SZ)"
bash tests/recovery.sh --yes --scenario combined --ssh-key "$SSH_KEY" --out "$HA_RUN"
python3 -m json.tool "$HA_RUN/metrics.json"
```

## Langkah 7: tunjukkan bukti eksperimen

```bash
cat results/campaign-20261118T062115Z/campaign-summary.md
cat results/campaign-20261118T062115Z/recovery-01/recovery.csv
```

Angka berikut berasal dari versi sebelum fitur pemulihan head dan checkpoint:

- 9 run: tiga normal, tiga FIFO, dan tiga recovery.
- 48 dari 48 Job `Complete` dan terverifikasi.
- Distribusi normal 3 / 3 / 3 pada setiap run.
- Urutan admission FIFO terjaga pada setiap run.
- Pemulihan worker berhasil 3 dari 3 kali, dengan waktu mulai Pod pengganti 142,212 sampai 146,672 detik.

Jika skenario gabungan dijalankan, tampilkan `head_failure.recovery_seconds` dan `job_failures[].resumed_units` dari entri `scenarios` di `metrics.json`, serta ringkasan `recovery_success`.

Kampanye formal dapat dijalankan ulang di luar sesi presentasi dengan:

```bash
bash scripts/run-campaign.sh --yes
```

Perintah tersebut memerlukan sekitar 30 menit, sehingga tidak perlu dijalankan saat demo langsung.

## Menutup collector

Jika Panel C digunakan, tunggu sekitar lima detik setelah Job selesai lalu tekan `Ctrl+C`. Setelah itu, di Panel A:

```bash
DEMO_RUN=$(cat .runtime/demo-run-path)
python3 evaluation/summarize.py --run "$DEMO_RUN" --shared "$SHARED_DIR"
cat "$DEMO_RUN/recovery.csv"
```

Collector merekam seluruh Job HPC yang terlihat selama demo. Cari nama `$RECOVERY_JOB` di `recovery.csv` untuk melihat perpindahan worker. Bukti checkpoint berasal dari event `checkpoint` dan `resumed`; bukti pemulihan head berasal dari log watchdog.

## Checklist lulus

| Pemeriksaan | Lulus bila |
|---|---|
| Node | Empat node `Ready` sebelum kegagalan |
| Kueue dan NFS | Pod sistem `Running`, PVC `Bound` |
| Job biasa | `Complete` dan `verified: true` |
| Worker mati | Worker berubah `NotReady` |
| Recovery | Pod baru muncul di worker lain |
| Checkpoint | Event `checkpoint` tercatat sebelum worker berhenti |
| Hasil recovery | UID Job tetap, Pod pengganti menunjukkan `resumed_units > 0`, dan hasil prima sama dengan baseline |
| Pemulihan node | Worker lama kembali `Ready` |
| Pemulihan head | Watchdog mencatat `recovery_action` dan `healthy`; ID container serta UID Job tetap |
| Layanan setelah pemulihan head | Checkpoint lama masih terbaca dan Job baru melalui SSH menghasilkan keluaran terverifikasi di NFS |

## Jika ada masalah saat presentasi

| Masalah | Tindakan |
|---|---|
| Checkpoint belum muncul | Periksa `bash scripts/hpc.sh status`, log Job, dan mount NFS. Lanjutkan setelah event `checkpoint` terlihat. |
| Recovery lebih lama dari hasil tersimpan | Tetap tunggu sampai timeout; 142–147 detik bukan SLA |
| Worker belum kembali | `docker start "$NODE"`, lalu `k wait --for=condition=Ready "node/$NODE" --timeout=180s` |
| Head tidak pulih dalam batas tunggu | Simpan log watchdog dan cek `systemctl status "hpc-head-recovery-$CLUSTER_NAME.service"`. Catat skenario sebagai gagal sebelum melakukan pemulihan manual. |
| Pod `ErrImageNeverPull` | Image belum dimuat ke node; gunakan hasil kampanye tersimpan dan perbaiki setelah presentasi |
| Collector menolak direktori | Jalankan ulang bagian persiapan untuk membuat nama `DEMO_RUN` baru |

## Pembersihan

Hapus Job demo tanpa menghapus hasil NFS:

```bash
for job in "${JOB:-}" "${RECOVERY_JOB:-}" "${HEAD_JOB:-}" "${SSH_JOB:-}"; do
  if [[ -n "$job" ]]; then
    k -n hpc delete job "$job" --ignore-not-found
  fi
done
```

Untuk menghapus seluruh cluster setelah presentasi:

```bash
bash scripts/teardown.sh --yes
```

Direktori `data/shared/` dan `results/` tetap disimpan.
