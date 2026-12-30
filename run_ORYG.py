"""
Ta wersja działała do moemntu implementacji identyfikatorów zbiorczych
"""


from typing import Callable
from KSEF.IDZty_ORYG import aktualizuj_ident_zbiorcze, polacz_mssql
from ksef import KSEFSDK
from ksef import KONWDOKUMENT
from tests import test_mix as T
from datetime import datetime, timedelta,timezone
from dotenv import load_dotenv
import os
import json
from pathlib import Path
import hashlib
import pyodbc
from typing import Tuple, Dict, Any, Optional
from zoneinfo import ZoneInfo

load_dotenv()

#############################################################################

conn = pyodbc.connect('DRIVER={ODBC Driver 18 for SQL Server};SERVER=db.intersnack.pl;DATABASE=ross;Trusted_Connection=yes; TrustServerCertificate=yes;timeout=600')
cursor = conn.cursor()

#############################################################################

NIP          = os.getenv('NIP')
TOKEN_TEST   = os.getenv('TOKEN_TEST')
TOKEN_DEMO   = os.getenv('TOKEN_DEMO')
TOKEN_PROD   = os.getenv('TOKEN_PROD')

#############################################################################
def KS():
    # K = KSEFSDK.initsdk(KSEFSDK.DEVKSEF, nip=NIP, token=TOKEN_TEST)
    # K = KSEFSDK.initsdk(KSEFSDK.PREKSEF, nip=NIP, token=TOKEN_DEMO)
    K = KSEFSDK.initsdk(KSEFSDK.PRODKSEF, nip=NIP, token=TOKEN_PROD)
    return K

#############################################################################
def _today():
    return datetime.now().strftime("%Y-%m-%d")

#############################################################################
def gen_numer_faktry():
    nr = "FV"
    data_f = datetime.now().isoformat()
    return nr + data_f

#############################################################################
def test1():
    # PRZYKLAD 1: Otworz sesję i zamknij sesję
    K = KS()
    K.start_session()
    K.close_session()
    K.session_terminate()

#############################################################################
def _send_invoice(path, action: Callable | None = None):
    print(path)
    with open(path, "r") as f:
        invoice = f.read()
    K = KS()
    K.start_session()
    status = K.send_invoice(invoice=invoice)
    print(status)
    if action is not None:
        action(K, status)
    K.close_session()
    K.session_terminate()
    return status

#############################################################################
def test2():
    # PRZYKLAD 2: wyślij niepoprawną fakture do KSEF
    path = T.testdatadir("FA_3_Przykład_9.xml")
    _send_invoice(path)

#############################################################################
def _prepare_invoice():
    inpath = T.testdatadir("FA_3_Przykład_9_pattern.xml")
    outpath = T.workdatadir("faktura.xml")
    zmienne = {
        KONWDOKUMENT.DATA_WYSTAWIENIA: _today(),
        KONWDOKUMENT.NIP: T.NIP,
        KONWDOKUMENT.NIP_NABYWCA: T.NIP_NABYWCA,
        KONWDOKUMENT.NUMER_FAKTURY: gen_numer_faktry()
    }
    KONWDOKUMENT.konwertuj(sou=inpath, dest=outpath, zmienne=zmienne)
    return outpath

#############################################################################
def test3():
    _prepare_invoice()

#############################################################################
def test4():
    # PRZYKŁAD 4: wyślij poprawną fakturę do KSEF
    outpath = _prepare_invoice()
    status = _send_invoice(path=outpath)
    print(status)

#############################################################################
def test5():
    # PRZYKŁAD 5: wyslij poprawną fakturę do KSEF i pobierz UPO
    outpath = _prepare_invoice()

    def wez_upo(K: KSEFSDK, status):
        ok, _, numer_ksef = status
        assert ok
        print("Pobierz UPO dla wysłanej faktury")
        upo = K.pobierz_upo()
        print(upo)

    status = _send_invoice(path=outpath, action=wez_upo)
    print(status)

#############################################################################
def test6():
    # PRZYKLAD 6: Pobierz istniejącą fakturę
    K = KS()
    faktura_ksef = "7497725064-20251207-0100A07C1B9B-7C"
    print(f"Pobierz fakturę o numerze: {faktura_ksef}")
    faktura = K.get_invoice(ksef_number=faktura_ksef)
    print(faktura)
    K.session_terminate()

#############################################################################
def test7():
    K = KS_NABYWCA()
    outpath = _prepare_invoice(patt=T.PRZYKLAD_ZAKUP_8)
    status = _send_invoice_K(K, path=outpath)
    print(status)
    ok, errmess, numer_ksef = status

#############################################################################
def test8():
    K = KS()
    res = K.get_invoices_zakupowe_metadata(
        date_from="2025-11-01", date_to="2025-12-31")
    print(res)
    K.session_terminate()

#############################################################################
def test9():
    K = KS()
    b = b'111111111'
    K.send_batch_session_bytes(payload=[b])
    K.session_terminate()

#############################################################################
def test10():
    K = T.KS_CERT()
    res = K.get_invoices_zakupowe_metadata(
        date_from="2025-12-21", date_to="2025-12-31")
    print(res)
    K.session_terminate()

#############################################################################
def print_dict(d, prefix="")-> None:
    if isinstance(d, dict):
        for key, value in d.items():
            print_dict(value, prefix + str(key) + ".")
    elif isinstance(d, list):
        for i, item in enumerate(d):
            print_dict(item, prefix + f"[{i}].")
    else:
        print(f"{prefix[:-1]} = {d}")

#############################################################################

# def zapisz_response_do_pliku(response, filename_prefix="ksef_response")-> None:
#     output_dir = Path("ksef_responses")
#     output_dir.mkdir(exist_ok=True)

#     filename = f"ksef_response_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"

#     with open(output_dir / filename, "w", encoding="utf-8") as f:
#         json.dump(response, f, ensure_ascii=False, indent=2)

#############################################################################

def pobierz_i_zapisz_faktury(subjectType: str, date_from:str, date_to:str, pageSize:int)-> None:
    offset = 0
    try:
        while True:
            response = K.search_incoming_invoices(subjectType, date_from, date_to, pageSize, offset)
            row_id, hwm = zapisz_json_do_bazy(subjectType, date_from, date_to, response, pageSize, offset)
            zapisz_pola_do_bazy(row_id, hwm)

            if response.get("isTruncated"):
                # limit 10 000: zawężamy zakres i zaczynamy od strony 0
                date_from = response["invoices"][-1]["permanentStorageDate"]
                offset = 0
            elif response.get("hasMore"):
                offset += 1
            else:
                break
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # offset = 0

    # while True:
        
    #     response                            = K.search_incoming_invoices(subjectType, date_from, date_to, pageSize, offset)
    #     row_id, permanentStorageHwmDate_sql     = zapisz_json_do_bazy(subjectType, date_from, date_to, response, pageSize, offset)

    #     if row_id != -1:
    #         zapisz_pola_do_bazy(row_id,permanentStorageHwmDate_sql)

    #     if response.get("isTruncated") is True:
    #         # przerwij i zawęż kryteria zapytania
    #         raise RuntimeError("Wynik został ucięty – należy zawęzić kryteria")

    #     if response.get("hasMore") is False:
    #         break

    #     offset += 1


#############################################################################

def zapisz_json_do_bazy(Subject_type: str, date_from: str, date_to: str, response_json: Dict[str, Any], page_size, offset) -> Tuple[int, Optional[datetime]]:

    """
    Zapisuje pojedynczy JSON do bazy SQL Server
    """
    json_str = json.dumps(response_json, ensure_ascii=False)
    hash_bytes = hashlib.sha256(json_str.encode("utf-8")).digest()
    has_more = response_json.get("hasMore", False)
    is_truncated = response_json.get("isTruncated", False)


    ile_faktur= len(response_json.get("invoices", []))
    pageSize= page_size
    offset= offset

    permanentStorageHwmDate_str = response_json.get("permanentStorageHwmDate", None)

    permanentStorageHwmDate = datetime.fromisoformat(permanentStorageHwmDate_str)
    permanentStorageHwmDate_sql = permanentStorageHwmDate.astimezone(timezone.utc).replace(tzinfo=None)

    dt_from = datetime.fromisoformat(date_from)
    dt_from_sql = dt_from.astimezone(timezone.utc).replace(tzinfo=None)
    dt_to = datetime.fromisoformat(date_to)
    dt_to_sql = dt_to.astimezone(timezone.utc).replace(tzinfo=None)

    mapping = {
                "Subject1": "OUT",
                "Subject2": "IN"
               }
    InOut = mapping.get(Subject_type, 0)

    try:
        cursor.execute("""
            INSERT INTO KSEF.KSeF_Response (
                InOut,  data_od_str,    data_do_str,    data_od,    data_do ,       InsertDate,            has_more,                is_truncated,    
                ile_faktur,                pageSize,             offset,                 response_json,                response_hash,   permanentStorageHwmDate_str, permanentStorageHwmDate
                )           
                    OUTPUT INSERTED.ID 
                    VALUES (?, ? , ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
            InOut,        date_from,       date_to,      dt_from_sql,        dt_to_sql ,   datetime.now(),     has_more,            is_truncated,  
            ile_faktur,   pageSize,           offset,            json_str,            hash_bytes,  permanentStorageHwmDate_str, permanentStorageHwmDate_sql
            )
        )

        row_id = cursor.fetchone()[0]
        conn.commit()
        # conn.commit()
        # cursor.execute("SELECT SCOPE_IDENTITY()")
        # row = cursor.fetchone()
        # row_id = row[0] if row and row[0] is not None else None

        if row_id is None:
            print("row_id raw:", row_id, type(row_id))  
            raise RuntimeError("Nie udało się pobrać ID rekordu KSeF_Response")
            

        return int(row_id),permanentStorageHwmDate_sql
    
    except Exception as e:
        print(f"Error saving to database: {e}")
        conn.rollback()
        return -1, None
    
#############################################################################

def zapisz_pola_do_bazy(row_id: int,permanentStorageHwmDate_sql: datetime) -> int:

    def to_sqlserver_datetime(dt_str: str) -> str:
        """        Konwertuje:        2026-01-13T12:13:17.866827+00:00        -> 2026-01-13 12:13:17.866827        """
        if not dt_str:
            return None
       
        dt = datetime.fromisoformat(dt_str)
       
        result = dt.strftime("%Y-%m-%d %H:%M:%S.%f")
        return result     
    
    def date_str_to_datetime(dt_str: str) -> datetime:

        if not dt_str:
            return None
       
        dt = datetime.fromisoformat(dt_str)
        dt_dt=dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt_dt


    try:
        # 1. Pobranie response_json
        cursor.execute(""" SELECT response_json    FROM KSEF.KSeF_Response  WHERE id = ?""",row_id)
        row = cursor.fetchone()
        if not row:
            raise ValueError(f"Brak rekordu KSeF_Response o id={row_id}")

        response_json = json.loads(row.response_json)



        # 2. Lista faktur (zmień klucz jeśli inny)
        invoices = response_json.get("invoices", [])

        if not invoices:
            return 0

        insert_sql = """
            INSERT INTO KSEF.KSeF_Invoice_Metadata (
                request_id,                ksef_number,                invoice_number,                invoice_hash,
                issue_date,                invoicing_date,             acquisition_date,              permanent_storage_date,
                seller_nip,                seller_name,                buyer_identifier_type,         buyer_identifier_value,
                buyer_name,                net_amount,                 vat_amount,                    gross_amount,
                currency,                  invoicing_mode,             invoice_type,                  form_code_system,
                form_code_schema_version,  form_code_value,            is_self_invoicing,             has_attachment
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """

        inserted = 0

        for inv in invoices:

            if date_str_to_datetime(inv["permanentStorageDate"])   >   permanentStorageHwmDate_sql:
                # Pomijaj faktury z datą większą niż permanentStorageHwmDate
                continue

            cursor.execute(insert_sql, (
                row_id,
                inv["ksefNumber"],
                inv["invoiceNumber"],
                inv["invoiceHash"],

                # daty
                inv["issueDate"],                       # DATE jako 'YYYY-MM-DD'
                to_sqlserver_datetime(inv["invoicingDate"]),
                to_sqlserver_datetime(inv["acquisitionDate"]),
                to_sqlserver_datetime(inv["permanentStorageDate"]),

                # sprzedawca
                inv["seller"]["nip"],
                inv.get("seller", {}).get("name", "BRAK"),

                # nabywca
                inv["buyer"]["identifier"]["type"],
                inv["buyer"]["identifier"]["value"],
                inv.get("buyer", {}).get("name", "BRAK"),

                # kwoty
                float(inv["netAmount"]),
                float(inv["vatAmount"]),
                float(inv["grossAmount"]),
                inv["currency"],

                # typy
                inv["invoicingMode"],
                inv["invoiceType"],

                # formCode
                inv["formCode"]["systemCode"],
                inv["formCode"]["schemaVersion"],
                inv["formCode"]["value"],

                # flagi
                int(inv["isSelfInvoicing"]),   # BIT
                int(inv["hasAttachment"])      # BIT
            ))
            inserted += 1

        conn.commit()
        return inserted
    
    except Exception as e:
        print(f"Error saving invoice to database: {e}")
        conn.rollback()   
        return -1     


#############################################################################

def pobierz_brakujace_dni() -> list[tuple[str, str]]:
    """
    Wyczytuje czas ostatniego sprawdzenia i w wyniku zwraca zakres od tego momentu do teraz do sprawdzenia
    """
    cursor.execute("""
                    with maks as
                    (
                    select max(a.[permanentStorageHwmDate]) as maks_data, a.[InOut] 
                    FROM [Ross].[KSEF].[KSeF_Response] as a     
                    group by a.[InOut]
                    ),
                    crooss as
                    (
                    select 'Subject1'  as [Subject],'OUT' as INOUT 
                    union 
                    select 'Subject2','IN' as INOUT
                    )
                   
                    SELECT
                    isnull(maks.maks_data,'2025-12-01 00:00:00.0000000') as od,
                    --isnull(DATEADD(nanosecond, 1000, maks.maks_data),'2025-12-01 00:00:00.0000000') as od,
                    cast(getdate() as datetime2(7)) as do ,
                    crooss.[Subject],crooss.INOUT 
                    from crooss
                    left join maks on crooss.INOUT=maks.InOut
                    """)
    
    return [(row.od, row.do, row.Subject) for row in cursor.fetchall()]

#############################################################################

def przetworz_dzien(subject_type: str, day_from: str, day_to:str, pageSize:int)-> None:

    dt_from     = datetime.fromisoformat(day_from)
    dt_to       = datetime.fromisoformat(day_to)

    # dt_from     = datetime.fromisoformat('2025-09-01 00:00:00.0000000')
    # dt_to       = datetime.fromisoformat('2025-12-01 00:00:00.0000000')

    dt_from_local = dt_from.replace(tzinfo=ZoneInfo("UTC"))
    dt_to_local = dt_to.replace(tzinfo=ZoneInfo("Europe/Warsaw"))

    date_from_UTC   = dt_from_local.isoformat()
    date_to_UTC     = dt_to_local.astimezone(timezone.utc).isoformat()

    print(f"Pobieranie faktur dla {subject_type} od {date_from_UTC} do {date_to_UTC}")


    pobierz_i_zapisz_faktury(subject_type, str(date_from_UTC), str(date_to_UTC), pageSize)

#############################################################################

def uzupelnij_brakujace_dni(pageSize:int=250)-> None:

    missing_days = pobierz_brakujace_dni()

    if not missing_days:
        print("Brak luk – baza kompletna")
        return

    for day_from, day_to, subject in missing_days:
        przetworz_dzien(subject, str(day_from), str(day_to), pageSize=pageSize)

#############################################################################


if __name__ == "__main__":


    K = KS()

    uzupelnij_brakujace_dni()   

#   IDZty sprawdzamy tylk o3x dziennie
    if datetime.now().hour in (7, 8, 12):
        aktualizuj_ident_zbiorcze(K)
    
    K.session_terminate()

    cursor.close()
    conn.close()


