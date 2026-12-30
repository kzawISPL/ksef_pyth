import requests
import pyodbc
import time
import os
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from dotenv import load_dotenv

load_dotenv()

#############################################################################
# KONFIGURACJA SQL SERVER (Oracle jest dostępny przez linked server)
#############################################################################

MSSQL_DRIVER = os.getenv("MSSQL_DRIVER", "ODBC Driver 17 for SQL Server")
MSSQL_SERVER = os.getenv("MSSQL_SERVER")
MSSQL_DATABASE = os.getenv("MSSQL_DATABASE", "master")
# Gdy MSSQL_USER jest puste, używane jest logowanie Windows
MSSQL_USER = os.getenv("MSSQL_USER")
MSSQL_PASSWORD = os.getenv("MSSQL_PASSWORD")


# Wartości stałych kolumn - dostosuj do swoich potrzeb
COMPANY_CODE = "D"
DIVISION = "D"

SQL_SELECT_ISTNIEJACE = """
    SELECT tnc_ksef_payment_id, tnc_ksef_id
    FROM OPENQUERY([ROSS-TEST],
        'SELECT tnc_ksef_payment_id, tnc_ksef_id
         FROM fin_tst.tnc_ksef_payment_ids')
"""

SQL_INSERT = """
    INSERT INTO OPENQUERY([ROSS-TEST],
        'SELECT
            company_code,
            division,
            tnc_ksef_payment_id,
            tnc_ksef_id,
            transaction_amount,
            sys_currency_code,
            system_date,
            notes
         FROM fin_tst.tnc_ksef_payment_ids')
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""

SQL_SELECT_MAKS_DATA = """
    SELECT system_date
    FROM OPENQUERY([ROSS-TEST],
        'SELECT max(system_date) as system_date
         FROM fin_tst.tnc_ksef_payment_ids')
"""
#############################################################################
# POŁĄCZENIE Z SQL SERVER
#############################################################################

def polacz_mssql():

    if not MSSQL_SERVER:
        raise RuntimeError("Brak MSSQL_SERVER w pliku .env")

    conn_str = (
        f"DRIVER={{{MSSQL_DRIVER}}};"
        f"SERVER={MSSQL_SERVER};"
        f"DATABASE={MSSQL_DATABASE};"
    )

    if MSSQL_USER:
        haslo = (MSSQL_PASSWORD or "")
        # .replace("}", "}}")
        conn_str += f"UID={MSSQL_USER};PWD={{{haslo}}};"
    else:
        conn_str += "Trusted_Connection=yes;"

    # autocommit=True: bez tego INSERT przez linked server może wymagać transakcji rozproszonej (MSDTC)
    # print(conn_str)
    return pyodbc.connect(conn_str, autocommit=True)



#############################################################################
# Funkcje pomocnicze do pobierania identyfikatorów zbiorczych z KSeF
#############################################################################
def data_utc(data_str: str) -> datetime:

    dt = datetime.fromisoformat(data_str.replace("Z", "+00:00"))

    if dt.tzinfo is None:
        raise ValueError(f"Data musi zawierać strefę czasową: {data_str}")

    return dt.astimezone(timezone.utc)


def format_data_ksef(dt: datetime) -> str:

    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def wykonaj_zapytanie_ksef(
    session,
    url,
    headers,
    body,
    params,
    continuation_token=None
):

    request_headers = headers.copy()

    if continuation_token:
        request_headers["x-continuation-token"] = continuation_token

    for proba in range(5):

        response = session.post(
            url,
            headers=request_headers,
            json=body,
            params=params,
            timeout=(15, 120)
        )

        if response.status_code == 429:

            retry_after = response.headers.get("Retry-After")

            try:
                czas = int(retry_after) if retry_after else 5
            except ValueError:
                czas = 5

            print(f"KSeF HTTP 429. Ponowienie za {czas} sekund.")
            time.sleep(czas)
            continue

        response.raise_for_status()

        return response.json()

    raise RuntimeError("Przekroczono limit prób zapytania do KSeF.")


#############################################################################
# Pobranie par (identyfikator, faktura) zapisanych już w Oracle
#############################################################################
def pobierz_istniejace(conn):

    with conn.cursor() as cursor:

        cursor.execute(SQL_SELECT_ISTNIEJACE)

        return {(wiersz[0], wiersz[1]) for wiersz in cursor.fetchall()}


#############################################################################
# ZAPIS IDENTYFIKATORA ZBIORCZEGO DO ORACLE PRZEZ OPENQUERY
#############################################################################

def zapisz_fakture_oracle(conn, faktura, data_utworzenia):

    payment = faktura.get("payment") or {}

    kwota = Decimal(str(payment.get("amount") or 0))

    waluta = payment.get("currency") or " "

    # data_systemowa = data_utc(data_utworzenia).date()
    data_systemowa = data_utc(data_utworzenia).replace(tzinfo=None)
    # notes = json.dumps(faktura, ensure_ascii=False)
    notes = faktura.get("description") or " "

    with conn.cursor() as cursor:

        cursor.execute(
            SQL_INSERT,
            COMPANY_CODE,
            DIVISION,
            faktura["collectiveIdentifierNumber"],
            faktura["ksefNumber"],
            kwota,
            waluta,
            data_systemowa,
            notes
        )


#############################################################################
# POBIERANIE IDENTYFIKATORÓW ZBIORCZYCH Z KSEF
#############################################################################

def pobierz_i_zapisz_ident_zbiorcze(
    date_from: str,
    date_to: str,
    page_size: int = 100,
    IDZ_KS=None
):

    if not 10 <= page_size <= 200:
        raise ValueError("page_size musi być w zakresie 10-200")

    data_od = data_utc(date_from)
    data_do = data_utc(date_to)

    if data_od > data_do:
        raise ValueError("Data początkowa jest późniejsza od końcowej")

    K = None
    conn = None

    liczba_faktur = 0

    try:

        # --------------------------------------------------
        # POŁĄCZENIE KSEF
        # --------------------------------------------------

        K = IDZ_KS

        headers = {
            "Authorization": f"Bearer {K._access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

        session = requests.Session()

        url_ident = K._base_url + "collective-identifiers/query"
        url_faktury = K._base_url + "collective-identifiers/invoices"

        # --------------------------------------------------
        # POŁĄCZENIE Z BAZĄ
        # --------------------------------------------------

        connIDZ = polacz_mssql()

        istniejace = pobierz_istniejace(connIDZ)

        zapisane_na_ident = {}

        for numer, _ in istniejace:
            zapisane_na_ident[numer] = zapisane_na_ident.get(numer, 0) + 1

        # --------------------------------------------------
        # ETAP 1 - WYSZUKIWANIE IDENTYFIKATORÓW
        # --------------------------------------------------

        print("Rozpoczynam wyszukiwanie identyfikatorów zbiorczych.")

        nowe_ident = {}

        zakres_start = data_od

        while zakres_start <= data_do:

            # Bezpieczny zakres krótszy niż maksymalne 100 dni.
            zakres_koniec = min(
                zakres_start + timedelta(days=99),
                data_do
            )

            body = {
                "dateCreatedFrom": format_data_ksef(zakres_start),
                "dateCreatedTo": format_data_ksef(zakres_koniec)
            }

            continuation_token = None

            while True:

                response = wykonaj_zapytanie_ksef(
                    session=session,
                    url=url_ident,
                    headers=headers,
                    body=body,
                    params={"pageSize": page_size},
                    continuation_token=continuation_token
                )

                for ident in response.get("collectiveIdentifiers", []):

                    numer = ident["collectiveIdentifierNumber"]

                    # Pomijamy identyfikatory już kompletne w bazie
                    if zapisane_na_ident.get(numer, 0) >= ident["invoiceCount"]:
                        continue

                    nowe_ident[numer] = ident

                continuation_token = response.get("continuationToken")

                if not continuation_token:
                    break

            print(f"Sprawdzono okres: {zakres_start} - {zakres_koniec}")

            # Kolejny zakres bez nakładania się dat
            zakres_start = zakres_koniec + timedelta(microseconds=1)

        print(f"Nowe lub niekompletne identyfikatory: {len(nowe_ident)}")

        if not nowe_ident:

            print("Brak nowych identyfikatorów zbiorczych.")

            return 0

        # --------------------------------------------------
        # ETAP 2 - POBIERANIE I ZAPIS FAKTUR
        # --------------------------------------------------

        print("Rozpoczynam pobieranie faktur.")

        numery = list(nowe_ident)

        # Grupowanie identyfikatorów po 10 sztuk
        for i in range(0, len(numery), 10):

            partia = numery[i:i + 10]

            print(
                f"Pobieranie partii identyfikatorów: "
                f"{i + 1} - {i + len(partia)}"
            )

            continuation_token = None

            while True:

                response = wykonaj_zapytanie_ksef(
                    session=session,
                    url=url_faktury,
                    headers=headers,
                    body={"collectiveIdentifierNumbers": partia},
                    params={"pageSize": 500},
                    continuation_token=continuation_token
                )

                for faktura in response.get("invoices", []):

                    numer = faktura["collectiveIdentifierNumber"]
                    klucz = (numer, faktura["ksefNumber"])

                    # Zabezpieczenie przed duplikatami (zamiast MERGE)
                    if klucz in istniejace:
                        continue

                    zapisz_fakture_oracle(
                        conn,
                        faktura,
                        nowe_ident[numer]["dateCreated"]
                    )

                    istniejace.add(klucz)
                    liczba_faktur += 1

                continuation_token = response.get("continuationToken")

                if not continuation_token:
                    break

        print("----------------------------------")
        print(f"Przetworzono identyfikatorów: {len(nowe_ident)}")
        print(f"Zapisano faktur: {liczba_faktur}")
        print("----------------------------------")

        return liczba_faktur

    finally:

        if conn:
            conn.close()

        # if K:
        #     K.session_terminate()


#############################################################################
# Wywołanie
#############################################################################
def aktualizuj_ident_zbiorcze(IDZ_KS):

    liczba = pobierz_i_zapisz_ident_zbiorcze(
        date_from="2026-01-01T00:00:00Z",
        date_to="2026-12-21T23:59:59Z",
        page_size=200,
        IDZ_KS=IDZ_KS
    )

    print(f"Łącznie zapisano faktur: {liczba}")

# polacz_mssql()
