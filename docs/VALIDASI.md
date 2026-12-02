# Status validasi implementasi

Catatan ini mencakup pengujian fitur recovery terbaru dan hasil cluster dari versi sebelumnya. Gunakan [PENGUJIAN.md](PENGUJIAN.md) untuk prosedur reproduksi.

## Pemeriksaan offline (tanpa cluster)

| Pemeriksaan | Hasil |
|---|---|
| `python3 -m unittest discover -s tests -v` | 12 pengujian lulus |
| `bash -n` pada seluruh skrip Bash di scripts dan tests | Lulus |
| Kompilasi sintaks Python di scripts, images, evaluation, dan tests | Lulus |
| Hitung ulang `summary.json` dari bukti kampanye historis | Sama pada 9 dari 9 run |

Pengujian Python mencakup lima regresi lama, penghentian proses berulang pada kedua workload, kesetaraan hasil dengan baseline, publikasi checkpoint yang terputus, slot rusak, isolasi UID Job, manifest, perhitungan metrik, dan keputusan watchdog dengan Docker yang disimulasikan.

## Pengujian pada cluster

Versi recovery terbaru memerlukan Linux atau WSL dengan systemd serta Docker Engine lokal. Pada sesi implementasi, Windows menolak akses ke Docker Engine dan layanan WSL. Upgrade, smoke test, kampanye regresi live, dan suite injeksi recovery belum dapat dijalankan. Belum ada hasil live untuk metrik watchdog dan checkpoint.

### Bukti historis pada versi sebelumnya

| Pemeriksaan | Hasil | Bukti |
|---|---|---|
| Topologi kind | Empat node `Ready` sebelum setiap run | `environment/nodes.json` |
| Eksekusi normal dan distribusi | 27 dari 27 Job terverifikasi dengan distribusi 3 / 3 / 3 pada tiap run | `normal-01..03` |
| Antrean FIFO (kuota satu pekerjaan) | 18 dari 18 Job terverifikasi. Urutan admission terjaga pada tiga run. | `fifo-01..03` |
| Worker mati dan pemulihan otomatis | 3 dari 3 berhasil. Pod pengganti mulai di worker lain setelah 142,212 hingga 146,672 detik. | `recovery-01..03` |
| Keseluruhan | 48 dari 48 Job `Complete` dan terverifikasi | `campaign-summary.md` |

Konfigurasi yang tercatat: tiap worker melaporkan sekitar 800m CPU dan 700 MiB allocatable pada host yang melaporkan 16 CPU dan sekitar 7,6 GiB RAM. Versi: kind v0.31.0, Kubernetes v1.35.0, Kueue v0.20.4.

Jalur bukti di tabel merujuk pada [kampanye yang tersimpan](../results/campaign-20261118T062115Z/campaign-summary.md) dan foldernya. Pada versi itu, Pod pengganti menghitung ulang dari awal setelah kehilangan worker. Semua node berbagi satu kernel, jam, CPU, dan RAM, sehingga hasil menggambarkan orkestrasi pada satu host.
