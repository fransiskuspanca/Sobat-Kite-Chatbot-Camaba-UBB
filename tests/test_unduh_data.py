"""Tes tombol Unduh data (Excel/CSV) di daftar admin."""

import csv
import io

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from openpyxl import load_workbook

from faq.models import Faq, FaqVariasi
from percakapan.models import ChatLog, Feedback, Sesi

pytestmark = pytest.mark.django_db

DAFTAR = [
    "faq_faq", "faq_faqvariasi",
    "percakapan_chatlog", "percakapan_feedback", "percakapan_sesi",
]


@pytest.fixture
def klien_admin():
    u = User.objects.create_superuser("unduh", "unduh@ubb.ac.id", "rahasia")
    c = Client()
    c.force_login(u)
    return c


@pytest.fixture
def data():
    f = Faq.objects.create(pertanyaan="Kapan pendaftaran dibuka?",
                           jawaban="Maret.", kategori="Pendaftaran")
    FaqVariasi.objects.create(faq=f, teks="pendaftaran mulai kapan")
    s = Sesi.objects.create(nama_lengkap="Siti Aminah", jenis_kelamin="P",
                            email="siti@contoh.id")
    ok = ChatLog.objects.create(log_id="a1", query="kapan daftar", tipe="jawaban",
                                skor=0.91234, faq=f, sesi=s, session_id=s.pk,
                                jawaban="Maret.")
    ChatLog.objects.create(log_id="a2", query="=HYPERLINK(\"x\")",
                           tipe="fallback", skor=0.1)
    Feedback.objects.create(log=ok, rating="up", komentar="mantap 👍")
    return f


def _csv(r):
    teks = b"".join(r.streaming_content).decode("utf-8")
    assert teks.startswith("\ufeff")
    return list(csv.reader(io.StringIO(teks.lstrip("\ufeff"))))


def _xlsx(r):
    return [list(b) for b in load_workbook(io.BytesIO(r.content)).active
            .iter_rows(values_only=True)]


@pytest.mark.parametrize("nama", DAFTAR)
def test_tombol_unduh_tampil_di_daftar(klien_admin, data, nama):
    html = klien_admin.get(reverse(f"admin:{nama}_changelist")).content.decode()
    assert "Unduh data" in html
    assert reverse(f"admin:{nama}_unduh_xlsx") in html
    assert reverse(f"admin:{nama}_unduh_csv") in html


@pytest.mark.parametrize("nama", DAFTAR)
def test_semua_daftar_bisa_diunduh_kedua_format(klien_admin, data, nama):
    r = klien_admin.get(reverse(f"admin:{nama}_unduh_xlsx"))
    assert r.status_code == 200
    assert "spreadsheetml" in r["Content-Type"]
    assert ".xlsx" in r["Content-Disposition"]
    assert len(_xlsx(r)) >= 2

    r = klien_admin.get(reverse(f"admin:{nama}_unduh_csv"))
    assert r.status_code == 200
    assert r["Content-Type"].startswith("text/csv")
    assert len(_csv(r)) >= 2


def test_isi_log_percakapan_lengkap(klien_admin, data):
    baris = _csv(klien_admin.get(reverse("admin:percakapan_chatlog_unduh_csv")))
    judul = baris[0]
    a1 = next(b for b in baris if "a1" in b)
    rekam = dict(zip(judul, a1))
    assert rekam["Pertanyaan camaba"] == "kapan daftar"
    assert rekam["Nama camaba"] == "Siti Aminah"
    assert rekam["Email camaba"] == "siti@contoh.id"
    assert rekam["Umpan balik"] == "Membantu"
    assert rekam["Komentar"] == "mantap 👍"
    assert rekam["FAQ tercocok"] == "Kapan pendaftaran dibuka?"
    assert rekam["Skor"] == "0.9123"


def test_unduhan_mengikuti_filter_dan_pencarian(klien_admin, data):
    url = reverse("admin:percakapan_chatlog_unduh_csv")
    baris = _csv(klien_admin.get(url + "?tipe=fallback"))
    assert len(baris) == 2 and "a2" in baris[1]

    baris = _csv(klien_admin.get(url + "?q=daftar"))
    assert len(baris) == 2 and "a1" in baris[1]


def test_tautan_unduh_membawa_filter_aktif(klien_admin, data):
    html = klien_admin.get(reverse("admin:percakapan_chatlog_changelist")
                           + "?tipe=fallback&p=1").content.decode()
    assert reverse("admin:percakapan_chatlog_unduh_xlsx") + "?tipe=fallback" in html
    assert "unduh-csv?tipe=fallback" in html
    assert "p=1" not in html.split("unduh-csv?")[1].split('"')[0]


def test_rumus_tidak_dijalankan(klien_admin, data):
    url = reverse("admin:percakapan_chatlog_unduh_xlsx")
    r = klien_admin.get(url + "?tipe=fallback")
    sel = [c for b in load_workbook(io.BytesIO(r.content)).active.iter_rows()
           for c in b if c.value == '=HYPERLINK("x")']
    assert sel and sel[0].data_type == "s"   # tersimpan sebagai TEKS, bukan rumus

    url = reverse("admin:percakapan_chatlog_unduh_csv")
    sel = [v for b in _csv(klien_admin.get(url + "?tipe=fallback")) for v in b]
    assert "'=HYPERLINK(\"x\")" in sel


def test_xlsx_tanggal_dan_variasi(klien_admin, data):
    baris = _xlsx(klien_admin.get(reverse("admin:faq_faq_unduh_xlsx")))
    rekam = dict(zip(baris[0], baris[1]))
    assert rekam["Variasi cara bertanya"] == "pendaftaran mulai kapan"
    assert rekam["Jumlah variasi"] == 1
    assert rekam["Aktif"] == "Ya"
    assert rekam["Dibuat"].year >= 2024       # datetime asli, bukan teks


def test_calon_camaba_bernomor(klien_admin, data):
    baris = _csv(klien_admin.get(reverse("admin:percakapan_sesi_unduh_csv")))
    assert baris[0][:3] == ["No", "Nama lengkap", "Jenis kelamin"]
    assert baris[1][:3] == ["1", "Siti Aminah", "Perempuan"]
    assert baris[1][4] == "1"                 # jumlah pertanyaan


def test_pengguna_tanpa_izin_lihat_ditolak(data):
    u = User.objects.create_user("tamu", password="x", is_staff=True)
    c = Client()
    c.force_login(u)
    assert c.get(reverse("admin:percakapan_sesi_unduh_csv")).status_code == 403


def test_belum_login_diarahkan_ke_login(data):
    r = Client().get(reverse("admin:percakapan_sesi_unduh_xlsx"))
    assert r.status_code == 302 and "login" in r["Location"]
