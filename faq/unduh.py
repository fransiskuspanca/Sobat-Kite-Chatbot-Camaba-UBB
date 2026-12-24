"""Unduh data daftar admin ke CSV atau Excel (.xlsx).

Panitia sering perlu mengolah data di luar panel: merekap pertanyaan camaba
untuk rapat, menghubungi balik calon camaba, atau melampirkan log ke laporan.
Tombol **Unduh data** di kanan atas setiap daftar besar mengunduh SEMUA baris
yang sedang tampil sesuai filter, pencarian, rentang tanggal, dan urutan yang
dipilih — bukan hanya 50 baris di halaman aktif.

Cara memakai di sebuah ModelAdmin::

    class ContohAdmin(UnduhDataMixin, ModelAdmin):
        actions_list = [TOMBOL_UNDUH]
        nama_berkas_unduh = "contoh"
        kolom_unduh = [
            ("Judul kolom", "nama_field"),
            ("Kolom turunan", lambda obj: obj.sesuatu()),
        ]
"""

from __future__ import annotations

import csv
from datetime import date, datetime
from typing import Any, Callable, Iterable, Iterator

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, StreamingHttpResponse
from django.utils import timezone
from unfold.decorators import action

# Dropdown di kanan atas daftar. Taruh di `actions_list` ModelAdmin.
TOMBOL_UNDUH = {
    "title": "Unduh data",
    "icon": "download",
    "items": ["unduh_xlsx", "unduh_csv"],
}

# Batas baris lembar Excel (1.048.576) dikurangi baris judul.
BATAS_BARIS_XLSX = 1_048_575

# Awalan yang membuat Excel/LibreOffice menafsirkan sel sebagai rumus.
# Pertanyaan camaba ditulis bebas, jadi teks seperti "=HYPERLINK(...)" harus
# tetap tampil sebagai teks, tidak dijalankan (CSV/formula injection).
_AWALAN_RUMUS = ("=", "+", "-", "@", "\t", "\r")

Kolom = tuple[str, "str | Callable[[Any], Any]"]


def _ambil(obj: Any, sumber: "str | Callable[[Any], Any]") -> Any:
    if callable(sumber):
        return sumber(obj)
    nilai = obj
    for bagian in sumber.split("__"):
        nilai = getattr(nilai, bagian, None)
        if nilai is None:
            return None
    return nilai


def _rapikan(nilai: Any) -> Any:
    """Nilai Python -> nilai sel yang wajar di kedua format."""
    if nilai is None:
        return ""
    if isinstance(nilai, bool):
        return "Ya" if nilai else "Tidak"
    if isinstance(nilai, datetime):
        # Excel tidak mengenal zona waktu; tampilkan dalam waktu server (WIB).
        if timezone.is_aware(nilai):
            nilai = timezone.localtime(nilai)
        return nilai.replace(tzinfo=None, microsecond=0)
    return nilai


def _teks_aman(nilai: Any) -> Any:
    if isinstance(nilai, str) and nilai.startswith(_AWALAN_RUMUS):
        return "'" + nilai
    return nilai


def baris_data(queryset: Iterable, kolom: list[Kolom]) -> Iterator[list[Any]]:
    for obj in queryset:
        yield [_rapikan(_ambil(obj, sumber)) for _, sumber in kolom]


def respons_csv(nama: str, kolom: list[Kolom], queryset: Iterable):
    """CSV UTF-8 ber-BOM, dialirkan baris demi baris.

    BOM membuat Excel membaca huruf & emoji dengan benar. Dialirkan supaya
    puluhan ribu log tidak perlu ditampung dulu di memori server.
    """

    class _Gema:
        def write(self, teks):
            return teks

    penulis = csv.writer(_Gema())

    def _sel(nilai):
        if isinstance(nilai, datetime):
            return nilai.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(nilai, date):
            return nilai.strftime("%Y-%m-%d")
        return _teks_aman(nilai)

    def _alir():
        yield "\ufeff" + penulis.writerow([j for j, _ in kolom])
        for baris in baris_data(queryset, kolom):
            yield penulis.writerow([_sel(n) for n in baris])

    respons = StreamingHttpResponse(_alir(), content_type="text/csv; charset=utf-8")
    respons["Content-Disposition"] = f'attachment; filename="{nama}.csv"'
    return respons


def respons_xlsx(nama: str, kolom: list[Kolom], queryset: Iterable,
                 judul_lembar: str = "Data", lebar: list[int] | None = None):
    """Excel mode write-only: hemat memori untuk data besar."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Font

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(judul_lembar[:31])
    lebar = lebar or [max(12, min(60, len(j) + 6)) for j, _ in kolom]
    from openpyxl.utils import get_column_letter
    for i, w in enumerate(lebar, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    tebal = Font(bold=True)
    atas = Alignment(vertical="top", wrap_text=True)

    def _judul(teks):
        sel = WriteOnlyCell(ws, value=teks)
        sel.font = tebal
        return sel

    def _sel(nilai):
        sel = WriteOnlyCell(ws, value=nilai)
        if isinstance(nilai, str):
            # Paksa teks: openpyxl menganggap string berawalan "=" sebagai rumus.
            sel.data_type = "s"
        if isinstance(nilai, datetime):
            sel.number_format = "yyyy-mm-dd hh:mm:ss"
        elif isinstance(nilai, date):
            sel.number_format = "yyyy-mm-dd"
        sel.alignment = atas
        return sel

    ws.append([_judul(j) for j, _ in kolom])
    for n, baris in enumerate(baris_data(queryset, kolom), start=1):
        if n > BATAS_BARIS_XLSX:
            break
        ws.append([_sel(v) for v in baris])

    respons = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument"
                     ".spreadsheetml.sheet")
    respons["Content-Disposition"] = f'attachment; filename="{nama}.xlsx"'
    wb.save(respons)
    return respons


class UnduhDataMixin:
    """Menambah tombol Unduh data (Excel/CSV) ke daftar admin unfold."""

    kolom_unduh: list[Kolom] = []
    nama_berkas_unduh: str = "data"
    lebar_kolom_unduh: list[int] | None = None

    # --- yang bisa disesuaikan per admin --------------------------------

    def get_kolom_unduh(self, request) -> list[Kolom]:
        return list(self.kolom_unduh)

    def queryset_unduh(self, request, queryset):
        """Hook untuk select_related/prefetch tambahan."""
        return queryset

    # --- inti -----------------------------------------------------------

    def _data_unduh(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        # Filter, pencarian, rentang tanggal, dan urutan dibaca persis
        # seperti halaman daftar — dari query string yang ikut di tautan.
        cl = self.get_changelist_instance(request)
        qs = self.queryset_unduh(request, cl.get_queryset(request))
        nama = (f"{self.nama_berkas_unduh}-"
                f"{timezone.localtime():%Y-%m-%d-%H%M}")
        if getattr(qs, "_prefetch_related_lookups", None):
            baris = qs.iterator(chunk_size=500)
        else:
            baris = qs.iterator(chunk_size=2000)
        return nama, self.get_kolom_unduh(request), baris

    @action(description="Excel (.xlsx)", url_path="unduh-xlsx", icon="table_view")
    def unduh_xlsx(self, request):
        nama, kolom, baris = self._data_unduh(request)
        judul = str(self.model._meta.verbose_name_plural).capitalize()
        return respons_xlsx(nama, kolom, baris, judul_lembar=judul,
                            lebar=self.lebar_kolom_unduh)

    @action(description="CSV (.csv)", url_path="unduh-csv", icon="description")
    def unduh_csv(self, request):
        nama, kolom, baris = self._data_unduh(request)
        return respons_csv(nama, kolom, baris)

    def changelist_view(self, request, extra_context=None):
        """Bawa filter yang sedang aktif ke tautan unduh.

        Tautan action unfold selalu polos (tanpa query string), jadi tanpa
        ini tombol akan selalu mengunduh semua data, bukan yang difilter.
        """
        respons = super().changelist_view(request, extra_context)
        konteks = getattr(respons, "context_data", None)
        qs = request.GET.copy()
        qs.pop("p", None)          # halaman tidak relevan: unduh semua halaman
        if not konteks or not qs:
            return respons
        akhiran = "?" + qs.urlencode()
        for item in konteks.get("actions_list") or []:
            for anak in item.get("items", [item]):
                if str(anak.get("path", "")).endswith(("/unduh-xlsx", "/unduh-csv")):
                    anak["path"] = anak["path"] + akhiran
        return respons
