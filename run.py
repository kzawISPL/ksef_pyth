"""
Przyrostowe pobieranie faktur i identyfikatorów zbiorczych z KSeF
w tych samych oknach czasowych.

Zasady:
  * jedna strona wyników = jedna transakcja (odpowiedź + faktury + punkt wznowienia),
  * kolumna permanentStorageHwmDate to PUNKT WZNOWIENIA: wszystko do tej daty jest w bazie,
  * powtórne pobranie tego samego zakresu nie tworzy duplikatów.

WYMAGANIE: KSEFSDK.search_incoming_invoices musi filtrować po dacie PermanentStorage,
sortować rosnąco i ustawiać restrictToPermanentStorageHwmDate=true.

Ponowne pobranie od wybranej daty:  python ryun.py --od 2025-12-01
"""
import argparse
import hashlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, Optional

import pyodbc
from dotenv import load_dotenv

import IDZty   
from ksef import KSEFSDK

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ksef")

CONN_STR = (
    "DRIVER={ODBC Driver 18 for SQL Server};SERVER=db.intersnack.pl;"
    "DATABASE=ross;Trusted_Connection=yes;TrustServerCertificate=yes;"
)

KIERUNKI = {"Subject1": "OUT", "Subject2": "IN"}
DATA_STARTOWA = datetime.combine(datetime.today(), datetime.min.time()) - timedelta(days=3)
# DATA_STARTOWA = datetime(2026, 12, 1)        # UTC
MAKS_OKNO = timedelta(days=89)               # API ogranicza długość zakresu dat
ROZMIAR_STRONY = 250
ZAKLADKA = timedelta(days=1)                # powtórka na wypadek opóźnień


# ---------------------------------------------------------------------------
# Daty
# ---------------------------------------------------------------------------
def na_utc(wartosc: Optional[str]) -> Optional[datetime]:
    """Tekst ISO 8601 -> datetime w UTC bez strefy (pod datetime2)."""
    if not wartosc:
        return None
    dt = datetime.fromisoformat(wartosc.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def na_iso(dt: datetime) -> str:
    """datetime UTC bez strefy -> tekst ISO 8601 dla API."""
    return dt.replace(tzinfo=timezone.utc).isoformat()


def teraz_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Baza danych
# ---------------------------------------------------------------------------
def pobierz_punkty_wznowienia(cursor) -> Dict[str, datetime]:
    cursor.execute("""
        SELECT InOut, MAX(permanentStorageHwmDate)
        FROM KSEF.KSeF_Response
        GROUP BY InOut
    """)
    return {row[0]: row[1] for row in cursor.fetchall() if row[1] is not None}


def zapisz_odpowiedz(cursor, inout: str, date_from: str, date_to: str,
                     response: Dict[str, Any], page_size: int, offset: int,
                     punkt: datetime) -> int:
    json_str = json.dumps(response, ensure_ascii=False)
    cursor.execute("""
        INSERT INTO KSEF.KSeF_Response (
            InOut, data_od_str, data_do_str, data_od, data_do, InsertDate,
            has_more, is_truncated, ile_faktur, pageSize, offset,
            response_json, response_hash,
            permanentStorageHwmDate_str, permanentStorageHwmDate
        )
        OUTPUT INSERTED.ID
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        inout, date_from, date_to, na_utc(date_from), na_utc(date_to), datetime.now(),
        bool(response.get("hasMore")), bool(response.get("isTruncated")),
        len(response.get("invoices", [])), page_size, offset,
        json_str, hashlib.sha256(json_str.encode("utf-8")).digest(),
        response.get("permanentStorageHwmDate"), punkt,
    ))
    row = cursor.fetchone()
    if row is None or row[0] is None:
        raise RuntimeError("Nie udało się pobrać ID rekordu KSeF_Response")
    return int(row[0])


def faktura_istnieje(cursor, ksef_number: str, inout: str) -> bool:
    cursor.execute("""
        SELECT TOP 1 1
        FROM KSEF.KSeF_Invoice_Metadata AS m
        JOIN KSEF.KSeF_Response AS r ON r.ID = m.request_id
        WHERE m.ksef_number = ? AND r.InOut = ?
    """, (ksef_number, inout))
    return cursor.fetchone() is not None


def zapisz_faktury(cursor, row_id: int, inout: str, faktury: list) -> int:
    sql = """
        INSERT INTO KSEF.KSeF_Invoice_Metadata (
            request_id, ksef_number, invoice_number, invoice_hash,
            issue_date, invoicing_date, acquisition_date, permanent_storage_date,
            seller_nip, seller_name, buyer_identifier_type, buyer_identifier_value,
            buyer_name, net_amount, vat_amount, gross_amount,
            currency, invoicing_mode, invoice_type, form_code_system,
            form_code_schema_version, form_code_value, is_self_invoicing, has_attachment
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    def kwota(x):
        return None if x is None else Decimal(str(x))

    dodane = 0
    for inv in faktury:
        if faktura_istnieje(cursor, inv["ksefNumber"], inout):
            continue

        sprzedawca = inv.get("seller") or {}
        nabywca = inv.get("buyer") or {}
        ident = nabywca.get("identifier") or {}
        form = inv.get("formCode") or {}

        cursor.execute(sql, (
            row_id, 
            inv["ksefNumber"], 
            inv.get("invoiceNumber"), 
            inv.get("invoiceHash"),
            inv.get("issueDate"),
            na_utc(inv.get("invoicingDate")),
            na_utc(inv.get("acquisitionDate")),
            na_utc(inv.get("permanentStorageDate")),
            sprzedawca.get("nip"), 
            sprzedawca.get("name") or "BRAK",
            ident.get("type"), 
            ident.get("value"), 
            nabywca.get("name") or "BRAK",
            kwota(inv.get("netAmount")), 
            kwota(inv.get("vatAmount")),
            kwota(inv.get("grossAmount")), 
            inv.get("currency"),
            inv.get("invoicingMode"), 
            inv.get("invoiceType"),
            form.get("systemCode"), 
            form.get("schemaVersion"), 
            form.get("value"),
            int(bool(inv.get("isSelfInvoicing"))),
            int(bool(inv.get("hasAttachment"))),
        ))
        dodane += 1
    return dodane


# ---------------------------------------------------------------------------
# Pobieranie
# ---------------------------------------------------------------------------
def pobierz_okno(ksef, conn, cursor, subject: str, od: datetime, do: datetime,
                 page_size: int) -> datetime:
    """Pobiera jedno okno dat. Zwraca datę, do której dane są kompletne."""
    inout = KIERUNKI[subject]
    date_from, date_to = na_iso(od), na_iso(do)
    offset = 0
    poprzednia = od

    while True:
        response = ksef.search_incoming_invoices(
            subject, date_from, date_to, page_size, offset)

        hwm = na_utc(response.get("permanentStorageHwmDate"))
        if hwm is None:
            raise RuntimeError("Brak permanentStorageHwmDate w odpowiedzi KSeF")
        granica = min(hwm, do)   # HWM może wykraczać poza koniec okna

        faktury = response.get("invoices", [])
        daty = [na_utc(f["permanentStorageDate"]) for f in faktury]
        if daty != sorted(daty) or (daty and daty[0] < poprzednia):
            raise RuntimeError("Wyniki nie są posortowane rosnąco po PermanentStorage")

        uciete = bool(response.get("isTruncated"))
        dalej = uciete or bool(response.get("hasMore"))
        if dalej and not daty:
            raise RuntimeError("API zapowiada dalsze dane, ale strona jest pusta")

        punkt = min(daty[-1], granica) if dalej else granica
        do_zapisu = [f for f, d in zip(faktury, daty) if d <= granica]

        try:
            row_id = zapisz_odpowiedz(cursor, inout, date_from, date_to,
                                      response, page_size, offset, punkt)
            dodane = zapisz_faktury(cursor, row_id, inout, do_zapisu)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        log.info("%s strona %s: %s faktur, %s nowych", inout, offset, len(faktury), dodane)

        if not dalej:
            return punkt

        if uciete:
            nowe_od = na_iso(daty[-1])
            if nowe_od == date_from:
                raise RuntimeError("Nie można zawęzić zakresu: zbyt wiele faktur z tą samą datą")
            date_from, offset = nowe_od, 0
        else:
            offset += 1
        poprzednia = daty[-1] if uciete else poprzednia


def okna(od: datetime, koniec: datetime):
    """Kolejne okna czasowe (UTC), wspólne dla faktur i identyfikatorów."""
    while od < koniec:
        do = min(od + MAKS_OKNO, koniec)
        yield od, do
        od = do


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--od", help="pobierz ponownie od daty RRRR-MM-DD (UTC)")
    args = parser.parse_args()

    conn = pyodbc.connect(CONN_STR, timeout=30)   # limit czasu logowania
    conn.timeout = 600                            # limit czasu zapytań
    conn_idz = None
    ksef = None
    try:
        cursor = conn.cursor()
        conn_idz = IDZty.polacz_mssql()
        istniejace = IDZty.pobierz_istniejace(conn_idz)
        ksef = KSEFSDK.initsdk(KSEFSDK.PRODKSEF, nip=os.getenv("NIP"), token=os.getenv("TOKEN_PROD"))

        if args.od:
            start = na_utc(args.od)
        else:
            punkty = pobierz_punkty_wznowienia(cursor)
            start = min(punkty.get(i, DATA_STARTOWA) for i in KIERUNKI.values())
            start -= ZAKLADKA

        for od, do in okna(start, teraz_utc()):
            log.info("Okno %s - %s (UTC)", od, do)

            # Najpierw identyfikatory: jeśli się nie uda, punkt wznowienia
            # faktur nie przejdzie dalej i okno zostanie powtórzone.
            IDZty.pobierz_ident_zbiorcze(ksef, conn_idz, istniejace, od, do)

            punkty_okna = [
                pobierz_okno(ksef, conn, cursor, subject, od, do, ROZMIAR_STRONY)
                for subject in KIERUNKI
            ]
            if min(punkty_okna) < do:   # doszliśmy do HWM
                break
    finally:
        try:
            if ksef is not None:
                ksef.session_terminate()
        finally:
            if conn_idz is not None:
                conn_idz.close()
            conn.close()


if __name__ == "__main__":
    main()
