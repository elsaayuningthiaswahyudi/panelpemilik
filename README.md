# Panel Pemilik Privat — SAS SMP Anti-Curang

Folder ini **khusus untuk pemilik aplikasi** dan terpisah sepenuhnya dari folder aplikasi pembeli ([aplikasi anti curang](../aplikasi%20anti%20curang)), sehingga pembeli aplikasi tidak dapat melihat atau mengakses Panel Pemilik.

## Cara Menjalankan

Klik dua kali `Jalankan_Panel_Pemilik.command` atau jalankan di terminal:

```bash
python3 owner_server.py 9091
```

Lalu buka: `http://localhost:9091`
- Password default awal: `OWNER2026` (bisa diubah setelah login di menu Pengaturan).
- Data autentikasi pemilik tersimpan terpisah di `data/owner_auth.db`.
- Terhubung ke database tagihan/lisensi aplikasi utama (`../aplikasi anti curang/data/sas_billing.db` atau atur env `SAS_BILLING_DB`).
