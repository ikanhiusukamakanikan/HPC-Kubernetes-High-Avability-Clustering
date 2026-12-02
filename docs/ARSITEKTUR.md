# Arsitektur dan batasan

Satu head node mengelola tiga compute node dalam cluster kind pada satu Docker Engine. Watchdog berjalan sebagai service systemd di host Linux. Aplikasi menyimpan progres ke NFS agar Job yang sama dapat dilanjutkan dari Pod pengganti.

```mermaid
flowchart TD
    U[Pengguna terminal Bash] -->|SSH localhost 2222| H
    M[Watchdog systemd pada host Linux] -->|Docker dan probe layanan| H
    subgraph H[Head node container kind]
        S[SSHD dan CLI hpc]
        A[API server scheduler etcd]
        Q[Kueue StrictFIFO]
        N[NFS Ganesha Pod hostNetwork]
        S --> A
        Q --> A
    end
    A --> W1[Compute node 1]
    A --> W2[Compute node 2]
    A --> W3[Compute node 3]
    W1 -->|NFS v4.1| N
    W2 -->|NFS v4.1| N
    W3 -->|NFS v4.1| N
    N --> D[Direktori host Linux data/shared]
```

## Pembagian komponen

Head memakai label `hpc.local/role=head`. NFS dan controller Kueue dipasang ke head dengan nodeSelector dan toleration control plane. SSH terpasang sebagai service systemd dalam container head, bukan container node tambahan. Dengan demikian tetap ada tepat empat container node kind; Pod NFS berjalan di container runtime internal head.

Worker memakai label `hpc.local/role=compute`. Template Job memiliki nodeSelector tersebut dan tidak memiliki toleration control plane. Kubernetes tetap mengelola jaringan dan DNS dengan komponen bawaan kind. Pod sistem dapat menggunakan worker; anggaran allocatable menyertakan kebutuhan mereka.

NFS Ganesha mengekspos `/shared` pada TCP 2049 melalui network namespace head. PV menunjuk ke IP internal head. Worker melakukan mount melalui NFSv4.1 dengan opsi `hard`. Akun SSH mengakses data yang sama di `/srv/hpc`. Ganesha memakai identitas server tetap dan menyimpan metadata recovery NFSv4 pada `/var/lib/hpc/ganesha` di container head, sehingga metadata tersedia saat Pod Ganesha diganti. Berkas hasil dan checkpoint tetap berada pada sumber bind mount di host.

## Pemulihan head

Watchdog memeriksa container kind berdasarkan ID dan label cluster yang dicatat saat instalasi. Saat container berhenti, watchdog menjalankan `docker start` pada ID tersebut. Jika Docker melaporkan container dipause, watchdog menjalankan `docker unpause`. Instalasi menetapkan kembali IP dan alias head pada bridge kind agar URL control plane, file handle ekspor, dan alamat PV tetap dapat dipakai.

Watchdog memeriksa systemd containerd dan kubelet, API `/readyz` yang mencakup koneksi etcd, kesiapan scheduler dan controller manager, banner SSH, respons RPC NFSv4, serta kesiapan Deployment NFS dan Kueue. Kegagalan layanan yang bertahan 30 detik memicu tindakan yang sesuai. Watchdog me-restart layanan systemd, memulai ulang Pod layanan melalui Deployment, atau me-restart container head yang sama jika control plane bermasalah. Setelah head mulai ulang, jendela startup 75 detik memberi waktu pemulihan sebelum restart layanan berikutnya. Interval polling 5 detik berlaku di antara putaran probe. Timeout dan jeda antartindakan memengaruhi durasi pemulihan. [Endpoint kesehatan Kubernetes](https://kubernetes.io/docs/reference/using-api/health-checks/), [alamat statis Docker](https://docs.docker.com/reference/cli/docker/network/connect/).

Kubelet memulai kembali static Pod dari manifest kubeadm. Etcd dan konfigurasi tetap pada filesystem container atau volume kind yang sama. Scheduler dan Kueue meneruskan rekonsiliasi Job dari etcd. Watchdog mencatat kondisi sehat ketika semua probe lulus. Mount NFS `hard` dapat memblokir I/O worker hingga NFS pulih. Skenario integrasi juga memeriksa autentikasi SSH, admission dan eksekusi Job baru, serta preservasi UID Job dan Workload yang menunggu.

## Pengiriman dan penjadwalan

CLI membuat `batch/v1 Job` dengan `suspend: true` dan label LocalQueue `hpc`. Kueue mengelola Workload dan menerima pekerjaan berdasarkan kuota ClusterQueue `hpc-queue`. ResourceFlavor menghubungkan kuota ke worker melalui label. Setelah admission, Kubernetes menentukan worker.

Semua pekerjaan menggunakan prioritas yang sama. StrictFIFO mengurutkan penerimaan Workload sesuai waktu pembuatannya; bukan jaminan urutan mulai atau selesai Job. Requests CPU/memori menjadi dasar kuota. Topology spread memakai `ScheduleAnyway` agar distribusi diupayakan tanpa menghalangi failover ketika worker berkurang. Tidak ada jaminan round robin atau pemerataan hasil kumulatif secara persis.

Dengan anggaran default 800m CPU per worker dan request 500m per pekerjaan, dua pekerjaan tidak muat bersamaan pada worker yang sama. Kuota 1500m CPU/384 MiB memungkinkan paling banyak tiga pekerjaan default admitted, bergantung pada kesiapan dan kebijakan controller. Saat satu worker mati, kapasitas eksekusi berkurang; job admitted bisa Pending sampai worker lain bebas.

## Batas sumber daya

`docker update` menerapkan quota CPU dan hard memory limit node. Node kind dapat melaporkan kapasitas host kepada scheduler. Karena itu skrip menghitung `kubeReserved` worker dari kapasitas yang dilaporkan dikurangi target anggaran Pod. Kubelet kemudian mengiklankan allocatable yang sesuai dan membatasi cgroup Pod.

`evictionHard.memory.available` worker diatur `1Mi` (kubelet menolak nilai 0) khusus lab agar reservasi memori tidak dihitung dua kali terhadap anggaran Pod yang kecil; hard limit Docker tetap berlaku. Ini meningkatkan risiko OOM saat beban melebihi anggaran. Head mempertahankan konfigurasi allocatable bawaan dan hanya diberi hard limit Docker; pekerjaan pengguna tidak dijadwalkan ke head. Konfigurasi ini adalah penyesuaian kind untuk eksperimen, bukan resep cluster produksi.

## Pemulihan pekerjaan

Job menggunakan `restartPolicy: Never`, `podReplacementPolicy: Failed`, `backoffLimit: 6`, serta batas waktu aktif 1800 detik. Toleration `not-ready`/`unreachable` adalah 30 detik. Waktu deteksi node mati dan pemrosesan controller tetap menambah latensi; 30 detik bukan janji waktu pemulihan total.

Kueue dijalankan dengan feature gate `FailureRecoveryPolicy=true`. Template Pod secara eksplisit memberi anotasi `kueue.x-k8s.io/safe-to-forcefully-delete: "true"`. Controller ini mengubah Pod yang tertahan terminating di node unreachable menjadi Failed setelah masa tunggunya. Job controller membuat Pod pengganti pada worker yang masih tersedia. Tidak perlu submit ulang, menghapus Job, atau menghapus finalizer secara manual.

Fitur tersebut masih Alpha pada versi yang ditetapkan. Setiap Pod independen menulis hasil dan checkpoint ke direktori UID percobaannya sendiri. Simulasi compute failure menghentikan container worker dengan timeout nol agar proses lama berhenti.

Workload `prime` dan `sum-squares` menggunakan checkpoint aplikasi setelah blok komputasi. State berisi cursor, agregat parsial, siklus lengkap, hasil siklus terakhir dan durasi komputasi kumulatif. Masing-masing workload mendefinisikan fungsi untuk menghitung satu blok dan memverifikasi hasil akhir. Workload lain dapat menggunakan penyimpanan yang sama dengan mendefinisikan state, satuan progres monotonik, validasi state, dan cara melanjutkan komputasi dari state tersebut.

Checkpoint disimpan menurut **UID Job Kubernetes** dan **UID Pod**. Masing-masing Pod menulis dua slot bergantian dengan berkas sementara, `fsync`, dan rename atomik pada direktori yang sama. Saat mulai, Pod pengganti memvalidasi versi format, identitas dan parameter Job, checksum, serta bentuk state. Ia memilih progres tertinggi yang valid dari seluruh percobaan. Berkas sementara atau slot rusak diabaikan. Percobaan tertinggal hanya dapat memperbarui slotnya sendiri. Jika belum ada checkpoint yang valid, Pod mulai dari progres nol. Keberhasilan Job memerlukan status `Complete` dan hasil terverifikasi.

## Catatan dari hasil pengukuran

Ringkasan hasil ada di [PENGUJIAN.md](PENGUJIAN.md). Tiga pengamatan relevan untuk arsitektur:

- **Waktu pemulihan worker historis sekitar 142 hingga 147 detik.** Run `recovery-01` mencatat deteksi sekitar 50 detik, toleration 30 detik, masa tunggu Kueue sekitar 65 detik, dan sekitar 1 detik untuk penjadwalan ulang. Menurunkan `EVICTION_SECONDS` bisa mempercepat failover dan meningkatkan kemungkinan eviction saat gangguan singkat.
- **Distribusi** merata 3 / 3 / 3 saat tiga Job berjalan bersamaan, tetapi pada kuota satu pekerjaan hampir semua Job mendarat di satu worker. Topology spread adalah preferensi (`ScheduleAnyway`), bukan jaminan; penyebab pastinya belum dibuktikan.
- **Kuota Kueue tidak mengecil saat worker mati**, sehingga Job admitted dapat Pending sampai worker sehat bebas.

## Batasan evaluasi

API, antrean, SSH, dan NFS memiliki masa henti selama pemulihan head tunggal. Watchdog bergantung pada host Linux dan Docker yang dapat beroperasi, serta container dan data etcd yang masih utuh. Kehilangan container atau disk, korupsi etcd, bentrok IP pada bridge, dan kegagalan fisik host memerlukan pemulihan di luar watchdog. Durabilitas checkpoint saat host kehilangan daya bergantung pada jaminan filesystem dan server NFS. Ada potensi komputasi ulang sejak checkpoint terakhir, khususnya sebelum checkpoint pertama atau saat I/O tertahan. Format ini mendukung state aplikasi yang kooperatif dengan satu pekerjaan logis per Job. Aplikasi dengan side effect eksternal, MPI, dan jaminan exactly-once saat partisi jaringan berada di luar cakupan. Semua Pod lab memakai UID Linux yang sama. Isolasi UID Job mencegah pencampuran state antar-Job, sementara kontrol akses antar pengguna berada di luar desain.

Log menggunakan timestamp UTC. Node berbagi kernel/clock host, sehingga perbandingan antar-node menggunakan clock host yang sama. Eksperimen mengukur perilaku orkestrasi lokal; hasilnya tidak mewakili jaringan atau performa cluster fisik terpisah.

Rujukan perilaku: [konfigurasi kind](https://kind.sigs.k8s.io/docs/user/configuration/), [Kueue ClusterQueue](https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/), [Kueue failure recovery](https://kueue.sigs.k8s.io/docs/tasks/manage/setup_failure_recovery/), [feature gate pada rilis yang dipakai](https://github.com/kubernetes-sigs/kueue/blob/v0.20.4/pkg/features/kube_features.go), [Job replacement policy](https://kubernetes.io/docs/concepts/workloads/controllers/job/), dan [Node Allocatable](https://kubernetes.io/docs/tasks/administer-cluster/reserve-compute-resources/).
