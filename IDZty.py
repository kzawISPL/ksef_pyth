"""
Pobieranie identyfikatorów zbiorczych z KSeF i zapis do Oracle (linked server).

Okno czasowe, sesję KSeF i połączenie z bazą przekazuje ryun.py.
"""
import os
import time
from datetime import datetime, timezone
from decimal import Decimal

import pyodbc
import requests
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

COMPANY_CODE = "D"
DIVISION = "D"

SQL_SELECT_ISTNIEJACE = """
    SELECT tnc_ksef_payment_id, tnc_ksef_id
    FROM OPENQUERY([ROSS-PROD],
        'SELECT tnc_ksef_payment_id, tnc_ksef_id
         FROM fin_prd.tnc_ksef_payment_ids')
"""

SQL_INSERT = """
    INSERT INTO OPENQUERY([ROSS-PROD],
        'SELECT
            company_code,
            division,
            tnc_ksef_payment_id,
            tnc_ksef_id,
            transaction_amount,
            sys_currency_code,
            system_date,
            notes
         FROM fin_prd.tnc_ksef_payment_ids')
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""


#############################################################################
# BAZA DANYCH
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
        haslo = (MSSQL_PASSWORD or "").replace("}", "}}")
        conn_str += f"UID={MSSQL_USER};PWD={{{haslo}}};"
    else:
        conn_str += "Trusted_Connection=yes;"

    # autocommit=True: bez tego INSERT przez linked server
    # może wymagać transakcji rozproszonej (MSDTC)
    return pyodbc.connect(conn_str, autocommit=True)


def pobierz_istniejace(conn) -> set:
    """Pary (identyfikator, numer KSeF) zapisane już w Oracle."""
    with conn.cursor() as cursor:
        cursor.execute(SQL_SELECT_ISTNIEJACE)
        return {(w[0], w[1]) for w in cursor.fetchall()}


def data_utc(data_str: str) -> datetime:
    dt = datetime.fromisoformat(data_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"Data musi zawierać strefę czasową: {data_str}")
    return dt.astimezone(timezone.utc)


def zapisz_fakture_oracle(conn, faktura, data_utworzenia):
    payment = faktura.get("payment") or {}
    with conn.cursor() as cursor:
        cursor.execute(
            SQL_INSERT,
            COMPANY_CODE,
            DIVISION,
            faktura["collectiveIdentifierNumber"],
            faktura["ksefNumber"],
            Decimal(str(payment.get("amount") or 0)),
            payment.get("currency") or " ",
            data_utc(data_utworzenia).replace(tzinfo=None),
            faktura.get("description") or " ",
        )


#############################################################################
# KSEF
#############################################################################
def strony(ksef, session, sciezka: str, body: dict, page_size: int):
    """Kolejne strony odpowiedzi (x-continuation-token), z obsługą HTTP 429."""
    token = None
    while True:
        for _ in range(5):
            headers = {
                "Authorization": f"Bearer {ksef._access_token}",
                "Accept": "application/json",
            }
            if token:
                headers["x-continuation-token"] = token

            response = session.post(
                ksef._base_url + sciezka,
                headers=headers,
                json=body,
                params={"pageSize": page_size},
                timeout=(15, 120),
            )
            if response.status_code != 429:
                break

            try:
                czas = int(response.headers.get("Retry-After") or 5)
            except ValueError:
                czas = 5
            print(f"KSeF HTTP 429. Ponowienie za {czas} sekund.")
            time.sleep(czas)
        else:
            raise RuntimeError("Przekroczono limit prób zapytania do KSeF.")

        response.raise_for_status()
        dane = response.json()
        yield dane

        token = dane.get("continuationToken")
        if not token:
            return


def pobierz_ident_zbiorcze(ksef, conn, istniejace: set,
                           od: datetime, do: datetime) -> int:
    """
    Pobiera identyfikatory utworzone w oknie od-do (datetime UTC bez strefy)
    i zapisuje brakujące faktury. Zbiór 'istniejace' jest uzupełniany.
    """
    def iso(dt):
        return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")

    zapisane_na_ident = {}
    for numer, _ in istniejace:
        zapisane_na_ident[numer] = zapisane_na_ident.get(numer, 0) + 1

    liczba = 0
    with requests.Session() as session:
        # ETAP 1 - nowe lub niekompletne identyfikatory
        nowe = {}
        body = {"dateCreatedFrom": iso(od), "dateCreatedTo": iso(do)}
        for dane in strony(ksef, session, "collective-identifiers/query", body, 100):
            for ident in dane.get("collectiveIdentifiers", []):
                numer = ident["collectiveIdentifierNumber"]
                if zapisane_na_ident.get(numer, 0) < ident["invoiceCount"]:
                    nowe[numer] = ident

        # ETAP 2 - faktury, po 10 identyfikatorów
        numery = list(nowe)
        for i in range(0, len(numery), 10):
            body = {"collectiveIdentifierNumbers": numery[i:i + 10]}
            for dane in strony(ksef, session, "collective-identifiers/invoices", body, 500):
                for faktura in dane.get("invoices", []):
                    numer = faktura["collectiveIdentifierNumber"]
                    klucz = (numer, faktura["ksefNumber"])
                    if klucz in istniejace:
                        continue
                    zapisz_fakture_oracle(conn, faktura, nowe[numer]["dateCreated"])
                    istniejace.add(klucz)
                    liczba += 1

    print(f"Identyfikatory do uzupełnienia: {len(nowe)}, zapisane pozycje: {liczba}")
    return liczba
