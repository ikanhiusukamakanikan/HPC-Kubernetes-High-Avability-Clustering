# Panduan menjalankan cluster

Semua perintah di bawah dijalankan dari root repository pada terminal Linux Ubuntu/Debian atau WSL 2, menggunakan Docker Engine lokal dengan container Linux dan cgroup v2. Setup membutuhkan internet untuk image, paket Debian, dan manifest Kueue. Tidak ada cloud atau layanan berbayar yang diperlukan.

## Lingkungan dan dependensi

Clone repository dari terminal Linux atau WSL 2 ke filesystem Linux. Ekspor NFS Ganesha VFS memerlukan filesystem seperti ext4 dengan file handle yang stabil. Hindari `/mnt/c`, `/mnt/d`, dan SMB untuk repository serta `SHARED_DIR`.

```bash
sudo apt-get update
sudo apt-get install -y git
mkdir -p ~/projects
cd ~/projects
git clone https://github.com/ikanhiusukamakanikan/HPC-Kubernetes-High-Avability-Clustering.git
cd HPC-Kubernetes-High-Avability-Clustering
```

Docker Engine rootful dan watchdog berjalan di sistem Linux yang sama. Verifikasi `systemctl show-environment`. Pada WSL 2, jika systemd belum aktif, tambahkan `systemd=true` di bawah bagian `[boot]` dalam `/etc/wsl.conf`. Jalankan `wsl --shutdown` dari PowerShell, lalu buka kembali distro Linux. Watchdog memerlukan `sudo` untuk memasang unit systemd.

Pasang Docker Engine mengikuti [panduan resmi Ubuntu](https://docs.docker.com/engine/install/ubuntu/) atau [Debian](https://docs.docker.com/engine/install/debian/). Pastikan akun dapat menjalankan `docker info` tanpa sudo, mengikuti [langkah pascainstalasi Docker](https://docs.docker.com/engine/install/linux-postinstall/). Keanggotaan grup docker memberikan kontrol setara root terhadap host lab.

Pasang perangkat lainnya:

```bash
sudo apt-get update
sudo apt-get install -y curl ca-certificates python3 python3-yaml openssh-client

case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64|arm64) ARCH=arm64 ;;
  *) echo 'Arsitektur belum didukung'; exit 1 ;;
esac
curl -fLo /tmp/hpc-kind "https://kind.sigs.k8s.io/dl/v0.31.0/kind-linux-$ARCH"
sudo install -m 0755 /tmp/hpc-kind /usr/local/bin/kind
curl -fLo /tmp/hpc-kubectl "https://dl.k8s.io/release/v1.35.0/bin/linux/$ARCH/kubectl"
curl -fLo /tmp/hpc-kubectl.sha256 "https://dl.k8s.io/release/v1.35.0/bin/linux/$ARCH/kubectl.sha256"
printf '%s  /tmp/hpc-kubectl\n' "$(cat /tmp/hpc-kubectl.sha256)" | sha256sum --check
sudo install -m 0755 /tmp/hpc-kubectl /usr/local/bin/kubectl

docker info --format 'Cgroup: {{.CgroupVersion}}; Driver: {{.Driver}}'
```

Output cgroup harus `2`; backend yang dirancang adalah Docker Engine rootful. Rootless Docker, Docker remote, dan Windows containers belum didukung. Pastikan kernel Linux memiliki dukungan client NFS v4; pada WSL gunakan kernel WSL terbaru. Mount NFS dilakukan kubelet di container node yang privileged.

Versi dasar: kind v0.31.0, Kubernetes v1.35.0 dengan digest image tetap, Kueue v0.20.4 dan API `v1beta2`. Versi image Debian/Python menggunakan tag distribusi; build berikutnya dapat mengambil pembaruan paket. Untuk reproduksi eksperimen, catat ID image yang dipakai dan jangan rebuild di tengah rangkaian pengujian.

Keempat node memiliki batas RAM total 8 GiB pada konfigurasi default. Sisakan RAM untuk OS, Docker, cache image, dan proses build. Saat bootstrap, kind membuat node tanpa batas. Skrip menerapkan batas CPU/RAM setelah instalasi paket dan sebelum Kueue serta NFS dijalankan.

## Konfigurasi awal

```bash
cp config/cluster.env.example config/cluster.env
# Jika belum mempunyai key, buat key khusus lab dengan nama ini:
ssh-keygen -t ed25519 -f "$HOME/.ssh/hpc_lab" -C hpc-lab
```

Edit `config/cluster.env`, minimal:

```bash
SSH_PUBLIC_KEY="$HOME/.ssh/hpc_lab.pub"
```

Private key tetap di host; hanya public key disalin ke head. Jika memakai nama key khusus, sertakan `-i ~/.ssh/hpc_lab` pada perintah SSH. File konfigurasi menggunakan sintaks Bash dan dibaca sebagai kode, sehingga hanya gunakan konfigurasi yang dipercaya.

```bash
bash scripts/check.sh
bash scripts/setup.sh
```

Setup membangun image, membuat empat node, dan memasang NFS client, SSH, Kueue, serta NFS. Pada tahap terakhir, setup memasang dan mengaktifkan unit `hpc-head-recovery-<CLUSTER_NAME>.service`. Pemasangan meminjam sebentar waktu henti head untuk mempertahankan IP PV pada bridge kind, lalu memeriksa layanan sebelum mengaktifkan watchdog.

Setup menolak menimpa cluster bernama sama. Untuk kegagalan di tahap watchdog, gunakan panduan troubleshooting agar dapat melanjutkan pemasangan pada cluster yang sama.

## Upgrade cluster existing

Dari working tree Linux yang sama dengan cluster existing, **pertahankan** `config/cluster.env`, `.runtime/kubeconfig`, dan direktori `SHARED_DIR`. Jalankan upgrade saat tidak ada Job aktif karena NFS di-rollout dan head dapat berhenti sementara.

```bash
bash scripts/upgrade-recovery.sh --yes
bash scripts/head-recovery.sh probe
bash tests/smoke.sh
```

Upgrade memuat image baru dengan tag `hpc-compute:checkpoint-v1`, memperbarui CLI di head, dan memasang watchdog. Job yang sudah dibuat tetap memakai template dan tag image sebelumnya. Job baru mendapat checkpoint secara default.

## Pemeriksaan setelah setup

Gunakan kubeconfig khusus proyek agar tidak mengubah konfigurasi cluster lain:

```bash
export KUBECONFIG="$PWD/.runtime/kubeconfig"
kubectl get nodes -o wide
kubectl get nodes -o custom-columns=NAME:.metadata.name,CPU:.status.allocatable.cpu,MEMORY:.status.allocatable.memory
kubectl -n kueue-system get pods
kubectl -n hpc-system get pods
kubectl -n hpc get pvc
docker stats --no-stream
bash scripts/head-recovery.sh probe
systemctl is-active hpc-head-recovery-hpc.service
bash tests/smoke.sh
```

Harapkan empat node `Ready`, controller Kueue dan NFS siap, serta PVC `Bound`. Worker harus melaporkan sekitar 800m CPU dan 700 MiB RAM allocatable. Smoke test memastikan pekerjaan prima menghasilkan 168 untuk rentang 1..1000 dan berkas hasil tersedia pada penyimpanan bersama. Jangan anggap PVC `Bound` sebagai bukti NFS berfungsi; mount dibuktikan oleh pekerjaan.

## Penggunaan dari host

```bash
JOB=$(bash scripts/hpc.sh submit --seconds 30 --limit 50000)
echo "$JOB"
bash scripts/hpc.sh status
bash scripts/hpc.sh queue
bash scripts/hpc.sh logs "$JOB"
bash scripts/hpc.sh wait "$JOB" --timeout 900
bash scripts/hpc.sh result "$JOB"
```

`--seconds` menetapkan durasi minimum komputasi yang terakumulasi antarpercobaan. Program menghitung per blok, mengulang siklus sampai durasi terpenuhi, lalu memverifikasi hasil. `prime` menghitung bilangan prima hingga `--limit` secara inklusif dan memverifikasi dengan sieve. `sum-squares` menghitung jumlah kuadrat dalam rentang 1 sampai `--limit` dan memverifikasi dengan rumus tertutup. Submit mencetak nama unik. `--name` dapat menetapkan nama DNS huruf kecil hingga 50 karakter.

```bash
bash scripts/hpc.sh submit --workload sum-squares --limit 20000 --seconds 30
bash scripts/hpc.sh submit --seconds 30 --checkpoint-interval 5
# Baseline pengujian tanpa checkpoint:
bash scripts/hpc.sh submit --seconds 30 --checkpoint-interval 0
```

Default `CHECKPOINT_INTERVAL=3` detik. Interval berlaku saat komputasi maju dan dapat tertunda oleh blok komputasi, penjadwalan CPU, atau I/O NFS. Perubahan default di `config/cluster.env` langsung berlaku untuk CLI host. Sinkronkan konfigurasi CLI SSH dengan `bash scripts/setup-ssh.sh --client-only`.

Perintah lain:

```bash
# Melihat manifest tanpa membuat Job:
bash scripts/hpc.sh submit --seconds 30 --dry-run
# Membatalkan Job; log/hasil yang sudah tersimpan tetap ada:
bash scripts/hpc.sh cancel "$JOB"
```

Log Kubernetes pada node mati dapat tidak tersedia; catatan progres yang sudah ditulis melalui NFS tetap menjadi bukti. `logs` menampilkan 100 baris terakhir per Pod; gunakan berkas `events.jsonl` untuk riwayat penuh.

## Login SSH ke head node

```bash
ssh -i ~/.ssh/hpc_lab -p 2222 hpc@127.0.0.1
# Di dalam head:
hpc status
JOB=$(hpc submit --seconds 30)
hpc wait "$JOB"
hpc result "$JOB"
ls /srv/hpc/output
exit
```

Satu akun `hpc` memiliki UID/GID 1000. Akses memakai key, password dan login root SSH dimatikan. Port hanya di-bind ke loopback host. Akun mendapat salinan kubeconfig administrator untuk administrasi lab satu pengguna. Akun ini dapat mengubah cluster; rancangan ini tidak menyediakan isolasi multiuser atau RBAC terbatas.

Jika menjalankan SSH dari Windows ke Engine di WSL, port localhost biasanya diteruskan oleh WSL; bila tidak, jalankan SSH dari terminal WSL yang sama. Pada rebuild cluster, host key berubah. Setelah memastikan cluster memang dibuat ulang, hapus entri lama dengan `ssh-keygen -R '[127.0.0.1]:2222'`.

## Lokasi hasil

Default direktori host:

```text
data/shared/
  input/                         berkas input tambahan pengguna
  output/<job>/<pod-uid>/
    attempt.json                 status percobaan terakhir yang sempat ditulis
    events.jsonl                 progres bertimestamp UTC
    result.json                  hasil terverifikasi dari percobaan sukses
  checkpoints/<job-uid>/<pod-uid>/
    slot-0.json, slot-1.json     state aplikasi dengan checksum
  logs/                          tempat tambahan untuk arsip pengguna
results/<run>/                   snapshot cluster dan laporan CSV
results/campaign-<waktu>/        keluaran run-campaign.sh (satu folder per run + ringkasan)
results/ha-<waktu>/              metrik skenario head, checkpoint, dan failover
```

Pekerjaan prima menggunakan parameter CLI; tidak membutuhkan berkas input. Direktori input tersedia untuk pengembangan workload berikutnya. `attempt.json` yang masih `Running` setelah worker mati berarti proses tidak sempat menulis status akhir; bandingkan dengan snapshot Kubernetes. Jangan menafsirkan nilai itu sebagai proses masih hidup.

`5Gi` pada PV/PVC adalah ukuran deklaratif, bukan kuota filesystem NFS. Pemakaian disk nyata mengikuti kapasitas direktori host. Berkas tidak dihapus otomatis agar bukti eksperimen tetap tersedia.

## Mengubah CPU dan RAM

Tiga lapisan konfigurasi memiliki fungsi berbeda:

| Parameter | Fungsi |
|---|---|
| `NODE_CPUS`, `NODE_MEMORY_MIB` | Batas nyata Docker untuk tiap node, default 1 CPU dan 2048 MiB |
| `HEAD_CPUS`, `HEAD_MEMORY_MIB` | Override opsional head; kosong mengikuti nilai umum |
| `WORKER_POD_CPU_M`, `WORKER_POD_MEMORY_MIB` | Anggaran scheduler untuk seluruh Pod per worker, termasuk Pod sistem |
| `QUEUE_CPU_M`, `QUEUE_MEMORY_MIB` | Total requests pekerjaan yang boleh diterima Kueue |
| `JOB_CPU_M`, `JOB_MEMORY_MIB` | Requests satu pekerjaan untuk penjadwalan dan perhitungan kuota |
| `JOB_LIMIT_CPU_M`, `JOB_LIMIT_MEMORY_MIB` | Batas satu container pekerjaan |

Contoh meningkatkan seluruh node menjadi 2 CPU/2 GiB dengan enam pekerjaan serentak:

```bash
NODE_CPUS=2
NODE_MEMORY_MIB=2048
WORKER_POD_CPU_M=1700
WORKER_POD_MEMORY_MIB=1600
QUEUE_CPU_M=3000
QUEUE_MEMORY_MIB=768
# Requests pekerjaan tetap 500m dan 128 MiB.
```

Sisakan kapasitas untuk OS node, kubelet, containerd, dan komponen jaringan. Requests pekerjaan harus muat pada worker, dan kuota antrean harus masuk akal terhadap kapasitas tiga worker. Kuota tetap tidak otomatis mengecil ketika satu worker mati: sebagian pekerjaan bisa menunggu scheduler walaupun sudah admitted.

Untuk menaikkan hanya head saat OOM:

```bash
HEAD_CPUS=2
HEAD_MEMORY_MIB=2048
```

Cara paling konsisten menerapkan perubahan adalah rebuild setelah mencadangkan hasil dan memastikan tidak ada pekerjaan yang perlu dipertahankan:

```bash
bash scripts/teardown.sh --yes
bash scripts/setup.sh
```

Teardown menghapus status Job di etcd, konfigurasi antrean, dan node. Data NFS serta `results/` tetap ada. Pengaturan CPU/RAM tidak mengubah file lama. Gunakan nama Job unik pada eksperimen berikutnya.

Untuk menaikkan hanya batas head tanpa rebuild, setelah mengedit konfigurasi:

```bash
source scripts/common.sh
docker update --cpus "$HEAD_CPUS" --memory "${HEAD_MEMORY_MIB}m" \
  --memory-swap "${HEAD_MEMORY_MIB}m" "${CLUSTER_NAME}-control-plane"
```

Perubahan worker sebaiknya memakai rebuild agar allocatable, kuota, dan konfigurasi CLI di head tetap konsisten. Perubahan `SSH_PORT`, `SHARED_DIR`, image node, atau nama cluster juga memerlukan rebuild.

## Menjalankan seluruh pengujian sekaligus

Setelah smoke test lulus, gunakan `bash scripts/run-campaign.sh` untuk regresi normal, FIFO, dan worker failover. Gunakan `bash tests/recovery.sh --yes --ssh-key ~/.ssh/hpc_lab` untuk injeksi kegagalan head, Pod, worker, dan kombinasi. Jalankan keduanya pada cluster lab yang sedang tidak dipakai. Panduan lengkap ada di [PENGUJIAN.md](PENGUJIAN.md).

## Menghapus cluster

```bash
bash scripts/teardown.sh --yes
```

Teardown menonaktifkan dan melepas unit watchdog terlebih dahulu, lalu menghapus cluster kind beserta status Kubernetes. Direktori `data/shared/`, termasuk checkpoint, dan `results/` tetap ada. Skrip memerlukan `--yes`.

Memeriksa bahwa cluster sudah hilang:

```bash
kind get clusters     # hpc tidak boleh tampil
docker ps             # tidak ada hpc-control-plane atau hpc-worker*
```

Bila kind masih mencatat cluster yang sudah rusak, `kind delete cluster --name hpc` menghapusnya langsung. Membangun ulang: `bash scripts/check.sh` lalu `bash scripts/setup.sh`.

Tidak ada perintah penghapusan rekursif data di skrip proyek. Simpan hasil eksperimen sebelum membersihkannya secara manual (misalnya `rm -rf data/shared/output`, yang dapat memerlukan `sudo` karena berkas dimiliki UID 1000).
