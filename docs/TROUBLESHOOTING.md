# Troubleshooting

Jalankan perintah kubectl dari host dengan `export KUBECONFIG="$PWD/.runtime/kubeconfig"`. Simpan log sebelum menghapus atau membuat ulang cluster.

## Setup terputus

Setup menolak cluster bernama sama. Jika gangguan terjadi pada tahap pemasangan watchdog, perbaiki penyebabnya dan jalankan ulang `bash scripts/head-recovery.sh install`. File `.runtime/head-<CLUSTER_NAME>.json` menyimpan ID container, nama bridge, dan IP PV yang diperlukan jika pemasangan terputus saat mengatur jaringan. Simpan file itu bersama kubeconfig.

## Head belum pulih

```bash
systemctl status hpc-head-recovery-hpc.service
sudo journalctl -u hpc-head-recovery-hpc.service -n 100 --no-pager
bash scripts/head-recovery.sh probe
docker inspect hpc-control-plane
```

Sesuaikan nama `hpc` dengan `CLUSTER_NAME`. Event status juga tersimpan di `.runtime/head-<CLUSTER_NAME>.jsonl`. Periksa apakah daemon Docker dan bridge kind tersedia, ID head masih sama, dan alamat yang dicatat masih bebas saat head berhenti. Jika terjadi bentrok IP, bebaskan alamat PV yang dicatat agar watchdog bisa mencoba `docker start` lagi. Gangguan storage dan korupsi etcd memerlukan pemulihan terpisah. Hentikan watchdog dengan `sudo systemctl stop hpc-head-recovery-hpc.service` selama pemeliharaan terencana, lalu aktifkan kembali dengan `sudo systemctl start hpc-head-recovery-hpc.service`.

## Head kehabisan memori

Periksa `docker stats --no-stream`, `docker inspect hpc-control-plane`, dan `docker logs hpc-control-plane`. Nama `hpc` mengikuti CLUSTER_NAME. Di node, `journalctl -u kubelet --no-pager -n 100` membantu memeriksa komponen yang gagal. Status OOMKilled dapat terlihat pada Pod, sedangkan OOM di dalam container node dapat mematikan proses tanpa menghentikan seluruh container.

Head 1 GiB adalah batas eksperimen yang ketat. Naikkan `HEAD_MEMORY_MIB=2048` atau lebih di konfigurasi dan ikuti panduan perubahan kapasitas. Jangan menyimpulkan kegagalan Kueue sebagai kegagalan logika antrean sebelum memastikan control plane stabil.

## Worker Ready tetapi pekerjaan Pending

```bash
kubectl describe nodes
kubectl -n hpc get pods -o wide
kubectl -n hpc describe pod NAMA_POD
kubectl -n hpc get workloads -o yaml
kubectl describe clusterqueue hpc-queue
```

Jika Insufficient cpu/memory, bandingkan allocatable dengan requests pekerjaan dan Pod sistem. Container limit Docker berbeda dari quota Kueue dan requests Pod. Setelah node mati, kuota Kueue tetap total semula sehingga Job admitted dapat menunggu worker sehat yang sedang sibuk.

Jika allocatable tidak sekitar target konfigurasi, periksa `docker exec NAMA_WORKER cat /var/lib/kubelet/config.yaml` dan log kubelet. Jangan menjalankan seluruh eksperimen sebelum alokasi ini benar. Jika mengubah kapasitas, lakukan rebuild sesuai panduan.

## Job tetap suspended

Pastikan controller Kueue Running, label queue pada Job benar, LocalQueue ada di namespace hpc, dan ClusterQueue Active. Baca `kubectl -n kueue-system logs deployment/kueue-controller-manager --all-containers=true --tail=100`. Webhook juga harus siap; rollout Deployment sukses tidak menjamin seluruh jalur webhook sudah dapat menerima request pada detik yang sama. Tunggu beberapa detik dan ulangi submit dengan nama baru jika request sebelumnya gagal sebelum Job tercipta.

## Mount NFS gagal

```bash
kubectl -n hpc-system logs deployment/nfs
kubectl -n hpc describe pod NAMA_POD
docker exec hpc-worker command -v mount.nfs
docker exec hpc-control-plane ls -ld /srv/hpc /srv/hpc/output
```

Ganti nama node sesuai konfigurasi. NFS client harus terpasang pada node, kernel host mendukung NFS v4, dan IP server pada PV harus sama dengan IP internal head. `Operation not supported` pada Ganesha VFS umumnya menuntut pemeriksaan filesystem direktori ekspor; gunakan ext4 Linux dan jangan `/mnt/d`. `Permission denied` saat menulis menuntut pemeriksaan UID 1000 dan owner direktori. Jangan mengatasinya dengan chmod 777 seluruh repository.

Untuk menguji akses dari satu worker secara manual pada lab:

```bash
HEAD_IP=$(kubectl get node hpc-control-plane -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}')
docker exec hpc-worker mkdir -p /mnt/hpc-check
docker exec hpc-worker mount -t nfs -o vers=4.1 "$HEAD_IP:/shared" /mnt/hpc-check
docker exec hpc-worker ls /mnt/hpc-check
docker exec hpc-worker umount /mnt/hpc-check
```

PV sudah Bound tidak memastikan server berjalan. Setelah rebuild, IP head dapat berubah; setup membuat ulang PV dalam cluster baru.

## ImagePullBackOff atau ErrImageNeverPull

Image lokal harus dimuat ke containerd internal kind. Untuk Job baru gunakan `kind load docker-image --name hpc hpc-compute:checkpoint-v1 hpc-nfs:local`. Job dari sebelum upgrade tetap memakai `hpc-compute:local`. Pertahankan image yang sama selama satu eksperimen.

## SSH gagal

Periksa path public key konfigurasi dan key yang diberikan lewat `ssh -i`. Jalankan `docker exec hpc-control-plane systemctl status ssh --no-pager` dan `docker exec hpc-control-plane sshd -t`. Pastikan port 2222 belum dipakai aplikasi lain. Key host berubah saat rebuild; hapus entri known_hosts lama hanya setelah memastikan perubahan itu memang akibat rebuild.

## Job tidak pulih setelah worker dihentikan

Untuk Job baru, cari event `checkpoint` pada percobaan awal dan `resumed` pada Pod pengganti di `data/shared/output/<job>/<pod-uid>/events.jsonl`. Nilai `resumed_units=0` menunjukkan belum ada checkpoint valid atau checkpoint dimatikan. Periksa UID Job, izin tulis, kapasitas NFS, dan apakah Pod dibuat sebelum upgrade. Berkas checkpoint ada di `data/shared/checkpoints/<job-uid>/`.

Periksa berurutan: container worker benar-benar stopped, node menjadi NotReady/Unknown, Pod mendapat deletionTimestamp, kemudian Pod menjadi Failed dan Pod pengganti dibuat. Periksa anotasi safe-to-forcefully-delete pada Pod serta argumen FailureRecoveryPolicy pada Deployment Kueue.

```bash
kubectl get nodes
kubectl -n hpc get pods -o wide
kubectl -n hpc get job NAMA_JOB -o yaml
kubectl -n hpc get pods -l hpc.local/job=NAMA_JOB -o yaml
kubectl -n kueue-system get deployment kueue-controller-manager -o yaml
```

Proses normal mencakup deteksi node, toleration, tambahan masa tunggu controller pemulihan, dan startup ulang. Timeout 900 detik pada panduan adalah batas observasi, bukan SLA. Jika melewatinya, simpan snapshot/log dan laporkan skenario gagal. Jangan menghapus finalizer atau force-delete Pod untuk membuat hasil eksperimen tampak berhasil. Setelah bukti disimpan, hidupkan node kembali untuk membersihkan kondisi terminal melalui kubelet.

Rujukan: [mekanisme failure recovery Kueue](https://kueue.sigs.k8s.io/docs/tasks/manage/setup_failure_recovery/).

## CSV atau summary.json menampilkan terlalu banyak Job

Collector merekam setiap Job `hpc-compute` yang ada di cluster, sehingga Job dari run sebelumnya ikut terhitung. Gejalanya: `jobs_observed` lebih besar dari Job yang dikirim, dan `failure_cases` lebih dari satu pada run dengan satu kegagalan. Pemisahan manual: filter `jobs.csv` dan `attempts.csv` berdasarkan awalan nama Job. Pencegahan: gunakan `bash scripts/run-campaign.sh`, atau bersihkan Job lama sebelum tiap run manual:

```bash
kubectl -n hpc delete jobs -l app=hpc-compute --wait=true
kubectl -n hpc get jobs,pods,workloads     # harus kosong
```

Berkas `current.tmp` pada folder hasil hanyalah berkas sementara collector, bukan bukti.

## run-campaign.sh berhenti di tengah

Pada Ctrl+C atau error, skrip otomatis menghentikan collector, menghidupkan kembali worker yang dimatikan, dan mengembalikan kuota antrean. Bila terminal tertutup paksa sehingga pembersihan tidak sempat berjalan, periksa dan pulihkan manual:

```bash
export KUBECONFIG="$PWD/.runtime/kubeconfig"
kubectl get nodes                                  # ada worker NotReady?
docker ps -a --filter name=hpc-worker              # lalu: bash scripts/restore-worker.sh NAMA_WORKER
kubectl describe clusterqueue hpc-queue | grep -i -A2 nominal   # kuota harus 1500m dan 384Mi
# kembalikan kuota bila tidak sesuai (dijalankan dalam bash -c agar terminal aman):
bash -c 'source scripts/common.sh; render "$ROOT/deploy/queue.yaml.tmpl" > "$ROOT/.runtime/queue.yaml"; k apply -f "$ROOT/.runtime/queue.yaml"'
pgrep -f scripts/collect.sh                        # collector yatim? hentikan dengan kill
```

Skrip menolak berjalan pada cluster yang kotor: bila pesan "Old Jobs/Pods/Workloads are still present" muncul, periksa Pod yang tertahan `Terminating` pada node yang mati (hidupkan node, lalu tunggu), kemudian ulangi.

## Skenario recovery gagal pada run otomatis

Run ditandai `CHECK` bila tidak tepat satu kasus kegagalan, pengganti berada di node yang sama, atau Job tidak Complete. Baca `problems` di `run-metrics.json` pada folder run, lalu `failures.jsonl`, `events.json`, dan `collector.log`. Jangan menghapus finalizer atau force-delete Pod secara manual; ulangi run setelah semua node `Ready`.
