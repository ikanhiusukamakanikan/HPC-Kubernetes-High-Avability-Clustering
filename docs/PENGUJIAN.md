# Pengujian dan analisis

Gunakan pengujian offline untuk memeriksa kode dan kampanye kind untuk mengukur recovery dan antrean. Bagian terakhir merangkum bukti historis dari kampanye sebelum perubahan watchdog dan checkpoint.

## Pemeriksaan offline

Tidak memerlukan Docker atau cluster:

```bash
python3 -m unittest discover -s tests -v
find scripts tests -name '*.sh' -exec bash -n {} \;
```

Paket `python3-yaml` diperlukan. Pemeriksaan meliputi hasil prima yang diketahui, penulisan output worker, template konfigurasi, penempatan Job, kebijakan pemulihan, dan perhitungan waktu pemulihan dari fixture. Fixture bukan hasil eksperimen cluster.

## Kampanye recovery head dan checkpoint

Setelah instalasi atau upgrade, jalankan pada cluster lab yang sedang tidak dipakai. Skenario menghentikan head atau worker dan dapat mengganggu pekerjaan yang sedang berjalan. Suite membuat dan membersihkan Job uji sendiri. Worker yang dimatikan untuk injeksi dinyalakan kembali setelah skenario selesai.

```bash
bash tests/smoke.sh
bash tests/recovery.sh --yes --ssh-key ~/.ssh/hpc_lab
# Pilih skenario atau tambah ulangan:
bash tests/recovery.sh --yes --scenario combined --reps 3 --ssh-key ~/.ssh/hpc_lab
```

Jika `--ssh-key` diabaikan, suite memakai path dari `SSH_PUBLIC_KEY` tanpa akhiran `.pub`. Private key terenkripsi harus tersedia melalui `ssh-agent` untuk SSH noninteraktif. Suite mencatat fingerprint koneksi SSH pertama di `known_hosts` khusus run dan memeriksa fingerprint yang sama pada koneksi berikutnya.

| Skenario | Gangguan dan syarat lulus |
|---|---|
| `head-stop`, `head-crash` | Hentikan head atau kirim SIGKILL. Container yang sama pulih, SSH dan NFS dapat digunakan, dan Job baru kembali melalui Kueue. |
| `head-service`, `head-nfs` | Hentikan service SSH atau freeze proses Ganesha. Watchdog memperbaiki layanan dan Job baru berhasil. |
| `pod-prime`, `pod-squares` | Hentikan container workload setelah checkpoint. Pod pengganti membaca progres nonnol untuk Job yang sama. |
| `worker` | Hentikan compute node setelah checkpoint. Pod pengganti pada node sehat meneruskan `sum-squares`. |
| `repeated` | Hentikan worker, lalu hentikan container Pod pengganti setelah ia menerbitkan checkpoint baru. Pod ketiga melanjutkan komputasi. |
| `combined` | Hentikan worker dan head secara berurutan. Head yang sama pulih dan Job melanjutkan di worker lain. |

Skenario head dan combined membandingkan UID node, Job, Workload pending, PV/PVC, antrean, serta konfigurasi Ganesha sebelum dan sesudah recovery. Semua skenario membandingkan hasil numerik dengan baseline yang dijalankan tanpa kegagalan. Pengujian offline juga mencakup kegagalan sebelum rename, checksum rusak, pemisahan UID Job, dan penghentian berulang proses pada kedua workload.

### Metrik

Suite menulis `metrics.json` di `results/ha-<waktu>/` atau direktori yang ditentukan dengan `--out`. Status gagal menghasilkan exit code nonnol. Timestamp menggunakan UTC.

| Metrik | Definisi |
|---|---|
| Recovery time head | Selisih permintaan injeksi hingga kondisi semua probe sehat. Bila Docker memulihkan crash sebelum polling watchdog, digunakan probe penuh pertama yang lulus setelah head dimulai kembali. |
| Recovery time Job | Selisih permintaan injeksi hingga event `resumed` pada Pod pengganti setelah membaca state. |
| Recovery success rate | Kasus yang memenuhi kriteria dibagi jumlah kasus yang dicoba. Tersedia per skenario, seluruh injeksi head, dan seluruh injeksi Job. Kasus berulang mencatat setiap injeksi. |
| Lost computation | Selisih nonnegatif antara progres terakhir yang teramati sebelum injeksi dan checkpoint yang dimuat, dalam unit aplikasi dan detik komputasi. Ini merupakan batas bawah karena blok setelah observasi terakhir mungkin ikut hilang. |
| Job completion time | Selisih timestamp pembuatan Job dan `completionTime` Kubernetes. Termasuk antrean, percobaan, dan pemulihan. |
| Checkpoint overhead | Jumlah dan waktu publikasi slot yang tercatat pada semua percobaan, persentasenya terhadap durasi aktif Job, serta selisih waktu penyelesaian baseline dengan interval 0 dan 3 detik. Waktu publikasi dapat mencakup tunggu I/O NFS. |

Nilai waktu bergantung pada host dan beban. Jalankan beberapa ulangan dengan konfigurasi tetap untuk membandingkan hasil. Berkas kampanye historis berasal dari versi sebelum perbaikan ini.

## Kampanye regresi normal, FIFO, dan worker

`scripts/run-campaign.sh` menjalankan skenario normal, FIFO, dan recovery, masing-masing tiga kali, **tanpa data kumulatif**. Cluster harus sudah berjalan (`bash scripts/setup.sh`).

```bash
bash scripts/run-campaign.sh                    # 3 skenario x 3 ulangan, sekitar 30 menit
bash scripts/run-campaign.sh --only recovery    # satu skenario saja
bash scripts/run-campaign.sh --reps 1 --recovery-seconds 30 --yes   # uji cepat
```

Opsi: `--reps N`, `--only normal,fifo,recovery`, `--out DIR`, `--recovery-seconds N` (default 120, sama dengan laporan), `--yes` (tanpa konfirmasi).

Cara skrip mencegah data kumulatif:

1. Sebelum setiap run, semua Job, Pod, dan Workload lama dihapus dari cluster; skrip menunggu sampai benar-benar kosong dan berhenti jika masih ada setelah tiga menit.
2. Setiap run memakai nama Job unik (misalnya `normal11181530r1-1`), sehingga berkas lama di NFS tidak tercampur.
3. Metrik dihitung hanya dari Job dengan awalan nama run itu. Jika `summary.json` mencatat lebih banyak Job daripada yang dikirim run tersebut, run ditandai `contaminated`.
4. Hasil ditulis ke folder baru `results/campaign-<waktu>/`; folder `results/` lama tidak diubah dan berkas NFS tidak dihapus.

Syarat lulus tiap run: normal 9 dari 9 Job terverifikasi; FIFO 6 dari 6 dengan urutan admission sama dengan urutan submit; recovery tepat satu kasus kegagalan dengan Pod pengganti di node lain dan terverifikasi. Jika skrip dihentikan di tengah, worker yang dimatikan dihidupkan kembali dan kuota antrean dikembalikan secara otomatis.

Keluaran:

```text
results/campaign-<waktu>/
  normal-01 .. normal-03/     jobs.csv, attempts.csv, recovery.csv, distribution.csv,
  fifo-01 .. fifo-03/         summary.json, run-metrics.json, snapshots.jsonl,
  recovery-01 .. recovery-03/ events.json, nodes.json, failures.jsonl (recovery),
                              nfs-output/ (salinan bukti NFS run itu)
  environment/                versi dan konfigurasi
  campaign-summary.csv        satu baris per run
  campaign-summary.md         tabel ringkas, median dan rentang waktu pemulihan
```

`campaign-summary.md` adalah sumber angka untuk Bab III. Skrip keluar dengan status tidak nol bila ada run yang bermasalah.

## Prosedur manual

Bagian berikut adalah prosedur yang sama dilakukan langkah demi langkah. Pakai hanya bila ingin mengendalikan sendiri tiap tahap.

## Pengumpulan bukti

Mulai collector di terminal pertama, sebelum mengirim pekerjaan. Gunakan direktori baru untuk setiap skenario dan pengulangan:

```bash
bash scripts/collect.sh results/normal-01
```

Collector menyimpan snapshot Job, Pod, dan Workload setiap sekitar dua detik, serta snapshot terakhir events dan node. Hentikan dengan Ctrl+C setelah seluruh pekerjaan selesai dan collector sempat merekam kondisi akhirnya. Jangan menghapus Job sebelum pengumpulan selesai. Collector tidak menghapus output NFS.

Semua Job HPC yang terlihat masuk snapshot, sehingga Job dari run sebelumnya membuat CSV dan `summary.json` bersifat kumulatif. Karena itu, **sebelum setiap run manual**, ekspor hasil run sebelumnya lalu bersihkan Job lama dan tunggu sampai kosong:

```bash
kubectl -n hpc delete jobs -l app=hpc-compute --wait=true
kubectl -n hpc get jobs,pods,workloads     # harus kosong sebelum collector dimulai
```

Gunakan nama unik per skenario/pengulangan dan jangan menjalankan eksperimen lain secara bersamaan. Saat menganalisis folder yang sudah kumulatif, pisahkan skenario menurut nama Job.

## Eksekusi normal dan distribusi

Setelah smoke test, gunakan 9 pekerjaan masing-masing minimal 20 detik:

```bash
for i in $(seq 1 9); do
  bash scripts/hpc.sh submit --name "normal01-$i" --seconds 20
  sleep 1
done
for i in $(seq 1 9); do
  bash scripts/hpc.sh wait "normal01-$i" --timeout 900
done
```

Harapkan semua Job Complete dan hasil terverifikasi. Evaluasi node yang dipilih dari attempts.csv. Karena penyebaran memakai preferensi scheduler, perbedaan jumlah percobaan antar-node tidak otomatis berarti gagal. Periksa apakah pekerjaan hanya dijalankan pada tiga worker dan mengapa distribusi tidak merata bila ada.

## Antrean FIFO

Gunakan kuota satu pekerjaan untuk mengamati admission secara jelas. Di terminal kedua:

```bash
export KUBECONFIG="$PWD/.runtime/kubeconfig"
kubectl patch clusterqueue hpc-queue --type=json -p='[
 {"op":"replace","path":"/spec/resourceGroups/0/flavors/0/resources/0/nominalQuota","value":"500m"},
 {"op":"replace","path":"/spec/resourceGroups/0/flavors/0/resources/1/nominalQuota","value":"128Mi"}
]'
```

Mulai collector dengan run `results/fifo-01`, lalu submit enam pekerjaan secara berurutan:

```bash
for i in $(seq 1 6); do
  bash scripts/hpc.sh submit --name "fifo01-$i" --seconds 15
  sleep 2
done
for i in $(seq 1 6); do
  bash scripts/hpc.sh wait "fifo01-$i" --timeout 900
done
```

Bandingkan urutan `created_at` dengan `admitted_at` di jobs.csv. Timestamp admission berasal dari kondisi Admitted Workload yang tertangkap collector. Jika timestamp sama sampai resolusi API atau data hilang, laporkan urutannya tidak dapat dibedakan; jangan mengarang urutan dari completion time. Raw Workload di snapshots.jsonl menyimpan creationTimestamp Workload untuk pemeriksaan lebih teliti.

Kembalikan kuota ke konfigurasi file sebelum skenario lain:

```bash
source scripts/common.sh
render "$ROOT/deploy/queue.yaml.tmpl" > "$ROOT/.runtime/queue.yaml"
k apply -f "$ROOT/.runtime/queue.yaml"
```

## Kegagalan dan pemulihan worker

Mulai collector `results/recovery-01`. Di terminal kedua, kirim satu pekerjaan 120 detik agar masih aktif saat worker dihentikan:

```bash
source scripts/common.sh
JOB=$(bash scripts/hpc.sh submit --name recovery01 --seconds 120)
k -n hpc wait --for=condition=Ready pod -l "hpc.local/job=$JOB" --timeout=180s
NODE=$(k -n hpc get pod -l "hpc.local/job=$JOB" -o jsonpath='{.items[0].spec.nodeName}')
echo "Job $JOB berjalan pada $NODE"
# Tunggu beberapa detik agar attempt.json awal tersedia pada NFS.
sleep 5
bash scripts/fail-worker.sh "$NODE" results/recovery-01
bash scripts/hpc.sh status
bash scripts/hpc.sh wait "$JOB" --timeout 900
bash scripts/hpc.sh result "$JOB"
```

Catatan: `source scripts/common.sh` mengaktifkan `set -euo pipefail` pada terminal interaktif, sehingga satu perintah gagal dapat menutup terminal. Untuk demo atau pengulangan, lebih aman memakai `scripts/run-campaign.sh` atau `export KUBECONFIG="$PWD/.runtime/kubeconfig"` dengan `alias k='kubectl --context kind-hpc'`.

Pod pengganti harus memiliki UID dan node berbeda, sementara nama Job tetap sama. Periksa snapshot, events.json, dan minimal dua direktori percobaan NFS. Percobaan awal boleh tetap mencatat Running pada file karena proses terputus; gunakan observed_pod_phase dan bukti penghentian container untuk menafsirkannya.

Setelah Job Complete, tunggu sekitar lima detik agar collector merekam kondisi terakhir, hentikan collector, kemudian hidupkan worker kembali:

```bash
bash scripts/restore-worker.sh "$NODE"
```

Skrip pemulihan node hanya menghidupkan container; ini bukan mekanisme memulihkan pekerjaan. Pekerjaan harus berhasil pada worker lain sebelum node lama dihidupkan. Tidak ada force-delete manual dalam prosedur ini. Jika timeout, simpan bukti kegagalan dan gunakan troubleshooting.

## Membuat CSV

Setelah collector berhenti, jalankan dari host. Sesuaikan `--shared` jika konfigurasi tidak memakai direktori default:

```bash
python3 evaluation/summarize.py --run results/recovery-01 --shared data/shared
```

| Berkas | Isi |
|---|---|
| `jobs.csv` | Waktu submit, admission pertama yang tertangkap, awal eksekusi pertama, completion, status, dan validasi |
| `attempts.csv` | Node, UID Pod, status dari file, fase Pod teramati, durasi, dan hasil tiap percobaan |
| `recovery.csv` | Job terdampak, node mati/pengganti, waktu kegagalan, awal percobaan pengganti, dan validasi |
| `distribution.csv` | Jumlah percobaan per node; termasuk percobaan yang terputus |
| `summary.json` | Jumlah Job teramati, Complete, hasil terverifikasi, dan kasus pemulihan |

Nilai yang tidak memiliki bukti dibiarkan kosong. `Unfinished` bukan otomatis gagal: bisa berarti collector dihentikan sebelum status akhir tersedia. Jika `failure_cases=0` pada skenario recovery, periksa apakah attempt awal sudah tercatat sebelum stop dan file failure ada; nilai nol bukan bukti tidak ada gangguan.

Metrik utama:

- Tingkat keberhasilan = Job Complete dengan hasil terverifikasi / Job yang dikirim. Cocokkan jumlah Job pada daftar submit dengan jobs_observed agar pekerjaan yang tidak pernah tertangkap tidak hilang dari denominator.
- Waktu antre = admission pertama yang tertangkap − creationTimestamp Job. Ini mencakup keterlambatan pembuatan Workload; gunakan timestamp Workload bila membutuhkan waktu antre Kueue murni.
- Turnaround = completionTime Job − creationTimestamp Job, termasuk antre dan seluruh percobaan.
- Durasi percobaan = monotonic elapsed_seconds di worker; percobaan mati bisa tidak memiliki nilai akhir.
- Waktu pemulihan = awal program pada percobaan pengganti di node lain − waktu permintaan stop worker. Termasuk deteksi, toleration, failure recovery, penjadwalan, mount, dan startup. Ini bukan waktu sampai hasil selesai.

`recovery.csv.verified` menandai validasi hasil percobaan pengganti pertama. Tetap periksa `jobs.csv.status=Complete`; validasi aplikasi dan keberhasilan orkestrasi merupakan dua bukti berbeda.

Lakukan tiga pengulangan untuk tiap skenario normal, FIFO, dan recovery dengan nama/direktori berbeda. Gunakan median serta rentang min–maks waktu pemulihan, dan catat parameter mesin, versi, dan batas sumber daya. Tidak ada target waktu pemulihan wajib; laporkan hasil nyata dan penyebab variasinya.

Arsipkan konfigurasi dan versi dari terminal host:

```bash
docker version > results/docker-version.txt
kind version > results/kind-version.txt
kubectl --kubeconfig .runtime/kubeconfig version -o yaml > results/kubernetes-version.yaml
docker image inspect hpc-compute:checkpoint-v1 hpc-nfs:local > results/images.json
cp config/cluster.env results/cluster.env
```

Jangan menyertakan `.runtime/kubeconfig` atau private key pada pengumpulan tugas. Untuk BAB III–IV nantinya, gunakan CSV dan bukti kejadian aktual; jangan mengisi angka estimasi seolah hasil pengukuran.

## Hasil historis pada versi sebelumnya

Kampanye yang tersimpan menjalankan tiga ulangan untuk setiap skenario dan menyelesaikan 48 dari 48 Job dengan hasil terverifikasi. Sumber angka adalah [ringkasan kampanye](../results/campaign-20261118T062115Z/campaign-summary.md) dan berkas per run di folder yang sama.

| Skenario | Hasil |
|---|---|
| Normal | 27 Job terverifikasi. Setiap run mencatat distribusi 3 / 3 / 3 dan median penyelesaian 44 detik. |
| FIFO | 18 Job terverifikasi. Urutan admission terjaga pada ketiga run dan waktu antre maksimum 80 hingga 84 detik. |
| Recovery worker | 3 Job terverifikasi. Worker pengganti selalu berbeda dan mulai setelah 142,212 hingga 146,672 detik. |

Versi historis mengulang pekerjaan dari awal pada Pod pengganti. Waktu pengukuran recovery worker berakhir ketika Pod pengganti mulai bekerja. Durasi itu mencakup deteksi node, toleration, pemrosesan Kueue, dan startup Pod. Catatan `attempt.json` dengan status `Running` dapat tertinggal dari proses yang berhenti mendadak. Gunakan status Job dan bukti node untuk menafsirkan percobaan tersebut.
