import os
import sys
import sqlite3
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


def login_as(client, username, password):
    return client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )


def test_aprobar_reserva_valida(client):
    r_pub = client.post("/reserva_online", data={
        "cliente_nombre": "Luis", "cliente_apellido": "Gomez", "cliente_telefono": "1144556677",
        "vehiculo_marca": "Peugeot", "vehiculo_modelo": "208", "vehiculo_patente": "AE123BC",
        "servicio_id": "1", "fecha": "2026-12-20", "hora": "10:00"
    })
    assert r_pub.status_code == 200

    login_as(client, "empleado", "empleado123")
    r_get = client.get("/reserva/1/aprobar")
    assert r_get.status_code == 200
    assert b"Luis Gomez" in r_get.data

    r_post = client.post("/reserva/1/aprobar", data={
        "email": "luis@mail.com", "direccion": "Av. Libertad 100"
    }, follow_redirects=True)
    assert r_post.status_code == 200
    assert b"aprobada" in r_post.data

    conn = lavadero_app.get_db()
    reserva = conn.execute("SELECT estado FROM reservas WHERE id = 1").fetchone()
    turno = conn.execute("SELECT * FROM turnos WHERE fecha = '2026-12-20'").fetchone()
    conn.close()

    assert reserva["estado"] == "Aprobada"
    assert turno is not None
    assert turno["estado"] == "Pendiente"
    assert "Originado de reserva online #1" in turno["observaciones"]

    r_agenda = client.get("/turnos?fecha=2026-12-20")
    assert b"Luis Gomez" in r_agenda.data


def test_aprobar_reserva_horario_ocupado(client):
    client.post("/reserva_online", data={
        "cliente_nombre": "Luis", "cliente_apellido": "Gomez", "cliente_telefono": "1144556677",
        "vehiculo_marca": "Peugeot", "vehiculo_modelo": "208", "vehiculo_patente": "AE123BC",
        "servicio_id": "1", "fecha": "2026-12-21", "hora": "10:30"
    })
    # Turno de 120 min a las 10:00 ocupa hasta las 12:00
    conn = lavadero_app.get_db()
    conn.execute(
        "INSERT INTO turnos (cliente_id, vehiculo_id, servicio_id, fecha, hora, estado) VALUES (1, 1, 3, '2026-12-21', '10:00', 'Pendiente')"
    )
    conn.commit()
    conn.close()

    login_as(client, "empleado", "empleado123")
    r = client.get("/reserva/1/aprobar", follow_redirects=True)
    assert b"ya no est\xc3\xa1 libre" in r.data

    conn = lavadero_app.get_db()
    turnos_cnt = conn.execute("SELECT COUNT(*) FROM turnos").fetchone()[0]
    conn.close()
    assert turnos_cnt == 1


def test_aprobar_reserva_patente_de_otro_cliente(client):
    # AA123BB pertenece a Juan Perez (cliente_id=1)
    client.post("/reserva_online", data={
        "cliente_nombre": "Otro", "cliente_apellido": "Cliente", "cliente_telefono": "1100001111",
        "vehiculo_marca": "Toyota", "vehiculo_modelo": "Corolla", "vehiculo_patente": "AA123BB",
        "servicio_id": "1", "fecha": "2026-12-22", "hora": "10:00"
    })

    login_as(client, "administrador" if False else "admin", "admin123")
    r = client.get("/reserva/1/aprobar", follow_redirects=True)
    assert b"pertenece a otro cliente" in r.data

    conn = lavadero_app.get_db()
    reserva = conn.execute("SELECT estado FROM reservas WHERE id = 1").fetchone()
    turnos_cnt = conn.execute("SELECT COUNT(*) FROM turnos").fetchone()[0]
    conn.close()
    assert reserva["estado"] == "Pendiente"
    assert turnos_cnt == 0


def test_rechazar_reserva(client):
    client.post("/reserva_online", data={
        "cliente_nombre": "Ana", "cliente_apellido": "Lopez", "cliente_telefono": "1144556688",
        "vehiculo_marca": "Renault", "vehiculo_modelo": "Clio", "vehiculo_patente": "AE456DE",
        "servicio_id": "1", "fecha": "2026-12-23", "hora": "11:00"
    })

    login_as(client, "empleado", "empleado123")
    r = client.post("/reserva/1/rechazar", follow_redirects=True)
    assert b"rechazada" in r.data

    conn = lavadero_app.get_db()
    reserva = conn.execute("SELECT estado FROM reservas WHERE id = 1").fetchone()
    turnos_cnt = conn.execute("SELECT COUNT(*) FROM turnos").fetchone()[0]
    conn.close()
    assert reserva["estado"] == "Cancelado"
    assert turnos_cnt == 0


def test_rollback_error_mitad_aprobacion(client, monkeypatch):
    client.post("/reserva_online", data={
        "cliente_nombre": "Carlos", "cliente_apellido": "Ruiz", "cliente_telefono": "1133221100",
        "vehiculo_marca": "Ford", "vehiculo_modelo": "Ka", "vehiculo_patente": "AF789GH",
        "servicio_id": "1", "fecha": "2026-12-24", "hora": "10:00"
    })

    login_as(client, "empleado", "empleado123")

    # Simular error al insertar turno en la misma transacción
    real_get_db = lavadero_app.get_db

    class FailingConn:
        def __init__(self, inner):
            self._inner = inner
        def execute(self, sql, params=()):
            if "INSERT INTO turnos" in sql:
                raise sqlite3.OperationalError("Error simulado a mitad de transacción")
            return self._inner.execute(sql, params)
        def commit(self):
            return self._inner.commit()
        def rollback(self):
            return self._inner.rollback()
        def close(self):
            return self._inner.close()

    monkeypatch.setattr(lavadero_app, "get_db", lambda: FailingConn(real_get_db()))

    r = client.post("/reserva/1/aprobar", data={
        "email": "carlos.ruiz@mail.com", "direccion": "San Martin 50"
    }, follow_redirects=True)
    assert b"No se pudo aprobar la reserva" in r.data

    conn = real_get_db()
    cli = conn.execute("SELECT * FROM clientes WHERE telefono = '1133221100'").fetchone()
    veh = conn.execute("SELECT * FROM vehiculos WHERE patente = 'AF789GH'").fetchone()
    res = conn.execute("SELECT estado FROM reservas WHERE id = 1").fetchone()
    turnos_cnt = conn.execute("SELECT COUNT(*) FROM turnos").fetchone()[0]
    conn.close()

    assert cli is None
    assert veh is None
    assert res["estado"] == "Pendiente"
    assert turnos_cnt == 0


def test_validaciones_extra_superposicion_patente_y_monto(client):
    login_as(client, "admin", "admin123")
    # Superposición por duración
    client.post("/turno/nuevo", data={
        "cliente_id": "1", "vehiculo_id": "1", "servicio_id": "3",
        "fecha": "2026-12-25", "hora": "10:00", "observaciones": ""
    })
    r_sup = client.post("/turno/nuevo", data={
        "cliente_id": "2", "vehiculo_id": "2", "servicio_id": "1",
        "fecha": "2026-12-25", "hora": "10:30", "observaciones": ""
    }, follow_redirects=True)
    assert b"ocupado" in r_sup.data

    # Patente duplicada sin 500
    r_pat = client.post("/vehiculo/nuevo", data={
        "cliente_id": "2", "marca": "Fiat", "modelo": "Uno",
        "patente": "aa-123-bb", "tipo": "Auto"
    }, follow_redirects=True)
    assert r_pat.status_code == 200
    assert b"ya se encuentra registrada a nombre de" in r_pat.data

    # Monto inválido sin 500
    r_pago = client.post("/pago/nuevo/1", data={
        "monto_abonado": "abc", "metodo_pago": "Efectivo"
    }, follow_redirects=True)
    assert r_pago.status_code == 200
    assert b"Ingres\xc3\xa1 un monto v\xc3\xa1lido" in r_pago.data
