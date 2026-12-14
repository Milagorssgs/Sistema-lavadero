import os
import sys
import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT_DIR)

from database.init_db import init_db
import app as lavadero_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_lavadero.db")
    monkeypatch.setenv("LAVADERO_DB", db_file)
    init_db(db_file)
    lavadero_app.app.config["TESTING"] = True
    with lavadero_app.app.test_client() as c:
        yield c


def login_admin(client):
    return client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=True)


def crear_turno_8000(client, fecha="2026-12-28", hora="10:00"):
    # Servicio id=2 es Lavado completo ($8000)
    client.post("/turno/nuevo", data={
        "cliente_id": "1", "vehiculo_id": "1", "servicio_id": "2",
        "fecha": fecha, "hora": hora, "observaciones": ""
    })


def test_01_primer_cobro_parcial_muestra_una_fila_y_boton(client):
    login_admin(client)
    crear_turno_8000(client)
    r = client.post("/pago/nuevo/1", data={"monto_abonado": "4000", "metodo_pago": "Efectivo"}, follow_redirects=True)
    assert r.status_code == 200
    assert b"Pago parcial" in r.data
    assert b"Saldo:" in r.data
    assert b"4000.0" in r.data
    assert b"Completar Pago" in r.data
    assert b"Ver cobros (1)" in r.data


def test_02_segundo_cobro_completa_turno_y_oculta_boton(client):
    login_admin(client)
    crear_turno_8000(client)
    client.post("/pago/nuevo/1", data={"monto_abonado": "4000", "metodo_pago": "Efectivo"})
    r = client.post("/pago/nuevo/1", data={"monto_abonado": "4000", "metodo_pago": "Tarjeta"}, follow_redirects=True)
    assert r.status_code == 200
    assert b"Ver cobros (2)" in r.data
    assert b"Pagado" in r.data
    assert b"Completar Pago" not in r.data

    conn = lavadero_app.get_db()
    turno = conn.execute("SELECT estado FROM turnos WHERE id = 1").fetchone()
    res = lavadero_app.resumen_turno(conn, 1)
    conn.close()
    assert turno["estado"] == "Finalizado"
    assert res["saldo"] == 0
    assert res["abonado"] == 8000


def test_03_cobro_mayor_al_saldo_rechazado(client):
    login_admin(client)
    crear_turno_8000(client)
    client.post("/pago/nuevo/1", data={"monto_abonado": "4000", "metodo_pago": "Efectivo"})
    r = client.post("/pago/nuevo/1", data={"monto_abonado": "5000", "metodo_pago": "Efectivo"}, follow_redirects=True)
    assert r.status_code == 200
    assert b"supera el saldo pendiente" in r.data


def test_04_ajuste_en_segundo_cobro_no_se_aplica(client):
    login_admin(client)
    crear_turno_8000(client)
    client.post("/pago/nuevo/1", data={"monto_abonado": "4000", "metodo_pago": "Efectivo"})
    client.post("/pago/nuevo/1", data={
        "monto_abonado": "4000", "metodo_pago": "Efectivo",
        "tipo_ajuste": "descuento", "porcentaje_ajuste": "50"
    })
    conn = lavadero_app.get_db()
    res = lavadero_app.resumen_turno(conn, 1)
    conn.close()
    assert res["total"] == 8000.0
    assert res["abonado"] == 8000.0
    assert res["saldo"] == 0.0


def test_05_tres_cobros_parciales_saldo_acumulado(client):
    login_admin(client)
    crear_turno_8000(client)
    client.post("/pago/nuevo/1", data={"monto_abonado": "2000", "metodo_pago": "Efectivo"})
    conn = lavadero_app.get_db()
    assert lavadero_app.resumen_turno(conn, 1)["saldo"] == 6000.0
    conn.close()

    client.post("/pago/nuevo/1", data={"monto_abonado": "3000", "metodo_pago": "Transferencia"})
    conn = lavadero_app.get_db()
    assert lavadero_app.resumen_turno(conn, 1)["saldo"] == 3000.0
    conn.close()

    client.post("/pago/nuevo/1", data={"monto_abonado": "3000", "metodo_pago": "Tarjeta"})
    conn = lavadero_app.get_db()
    res = lavadero_app.resumen_turno(conn, 1)
    conn.close()
    assert res["abonado"] == 8000.0
    assert res["saldo"] == 0.0
    assert res["estado"] == "Pagado"


def test_06_turno_sin_saldo_no_muestra_boton(client):
    login_admin(client)
    crear_turno_8000(client)
    r = client.post("/pago/nuevo/1", data={"monto_abonado": "8000", "metodo_pago": "Efectivo"}, follow_redirects=True)
    assert b"Completar Pago" not in r.data


def test_07_dashboard_y_reportes_suman_abonados_reales(client):
    login_admin(client)
    crear_turno_8000(client, fecha="2026-12-28", hora="10:00")
    client.post("/pago/nuevo/1", data={"monto_abonado": "3000", "metodo_pago": "Efectivo"})
    r_dash = client.get("/dashboard")
    assert b"3000" in r_dash.data
    r_rep = client.get("/reportes?periodo=mensual&mes=2026-12")
    assert b"3000" in r_rep.data
