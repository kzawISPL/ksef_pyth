import oracledb

oracledb.init_oracle_client(
    lib_dir=r"C:\ODAC121024Xcopy_x64\instantclient_12_1"
)

print("Oracle Client:", oracledb.clientversion())

try:
    conn = oracledb.connect(
        user="ISPLSQL",
        password="ISPLSQL",
        dsn="RSIS-TEST-001.ERP1.INTERSNACK-CN.net:1521/TEST"
    )

    cursor = conn.cursor()

    cursor.execute("SELECT SYSDATE FROM DUAL")

    for row in cursor:
        print(row)

    cursor.close()
    conn.close()

except oracledb.Error as e:
    print("Błąd połączenia:", e)