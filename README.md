# Cluster HPC Kubernetes dengan Pemulihan Otomatis

Cluster proyek akhir memakai kind di Docker Engine dengan satu head node dan tiga compute node. Head menjalankan control plane, Kueue StrictFIFO, NFS, dan SSH. Watchdog systemd pada host Linux memulihkan container head yang sama dan memeriksa layanan setelah recovery. Job prima dan jumlah kuadrat menyimpan checkpoint di NFS agar Pod pengganti dapat melanjutkan komputasi. Status Kubernetes dan antrean tetap berada di etcd.

Kampanye historis yang tersimpan mencatat 48 Job terverifikasi dalam sembilan run, termasuk tiga kali failover worker. Angka ini berasal dari versi sebelum watchdog dan checkpoint. Status pengujian fitur terbaru tersedia di [status validasi](docs/VALIDASI.md).

## Mulai dari sini

1. Baca [panduan menjalankan](docs/PANDUAN.md) untuk dependensi dan perintah lengkap.
2. Pelajari [arsitektur dan batasan](docs/ARSITEKTUR.md).
3. Gunakan [panduan pengujian dan analisis](docs/PENGUJIAN.md) setelah cluster berjalan.
4. Jika ada kendala, lihat [troubleshooting](docs/TROUBLESHOOTING.md).
5. Lihat [status validasi](docs/VALIDASI.md) untuk membedakan pemeriksaan offline, pengujian cluster, dan hal yang belum dibuktikan.
6. Untuk presentasi, ikuti [panduan demo](docs/DEMO.md).

Ringkasan perintah di Linux/WSL dengan Docker Engine lokal:

```bash
mkdir -p ~/projects
cd ~/projects
git clone https://github.com/ikanhiusukamakanikan/HPC-Kubernetes-High-Avability-Clustering.git
cd HPC-Kubernetes-High-Avability-Clustering
cp config/cluster.env.example config/cluster.env
# Edit SSH_PUBLIC_KEY terlebih dahulu.
bash scripts/check.sh
bash scripts/setup.sh
bash scripts/hpc.sh submit --seconds 30
bash scripts/hpc.sh submit --workload sum-squares --limit 20000 --seconds 30
bash scripts/hpc.sh status
ssh -p 2222 hpc@127.0.0.1

# Seluruh pengujian (normal, FIFO, recovery; 3 ulangan; tanpa data kumulatif):
bash scripts/run-campaign.sh
bash tests/recovery.sh --yes --ssh-key ~/.ssh/hpc_lab

# Hapus cluster (data/shared dan results tetap):
bash scripts/teardown.sh --yes
```

Secara default, setiap node dibatasi pada **1 vCPU dan 2048 MiB RAM**. Worker menyediakan 800m CPU dan 700 MiB untuk Pod, termasuk komponen sistem. Kuota Kueue total 1500m CPU dan 384 MiB. Setiap pekerjaan meminta 500m CPU dan 128 MiB.

Untuk cluster existing gunakan [panduan upgrade](docs/PANDUAN.md#upgrade-cluster-existing). Keempat node berbagi satu Docker Engine. API, SSH, dan NFS dapat terputus sementara selama recovery head, dan pemulihan bergantung pada container head, host, serta data yang masih tersedia.

## Struktur

```text
config/       parameter pengguna
deploy/       template kind, NFS, dan Kueue
images/       image komputasi dan NFS Ganesha
scripts/      setup, CLI, pengumpulan data, dan simulasi
evaluation/   pembuat CSV dari snapshot dan log eksekusi, serta metrik kampanye
tests/        pemeriksaan offline dan uji integrasi
docs/         panduan Bahasa Indonesia
```

Rujukan: [kind v0.31.0](https://github.com/kubernetes-sigs/kind/releases/tag/v0.31.0), [konfigurasi kind](https://kind.sigs.k8s.io/docs/user/configuration/), [instalasi Kueue](https://kueue.sigs.k8s.io/docs/getting-started/installation/), [ClusterQueue](https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/), dan [Kubernetes Job](https://kubernetes.io/docs/concepts/workloads/controllers/job/).
