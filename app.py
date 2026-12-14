from flask import Flask, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
import sqlite3
import os
import re
from datetime import datetime, timedelta

app = Flask(__name__)
app.secret_key = 'super_secret_key_academica'
DEFAULT_DB_PATH = os.path.join(os.path.dirname(__file__), 'database.db')

def get_db():
    db_path = os.environ.get('LAVADERO_DB', DEFAULT_DB_PATH)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def resumen_turno(conn, turno_id):
    turno = conn.execute(
        'SELECT t.id, t.estado, s.precio FROM turnos t JOIN servicios s ON t.servicio_id = s.id WHERE t.id = ?',
        (turno_id,)
    ).fetchone()
    if not turno:
        return None
    pagos = conn.execute('SELECT * FROM pagos WHERE turno_id = ? ORDER BY id ASC', (turno_id,)).fetchall()
    total = float(pagos[0]['monto_total']) if pagos else float(turno['precio'])
    abonado = round(sum(float(p['monto_abonado']) for p in pagos), 2)
    saldo = round(total - abonado, 2)
    estado = 'Pagado' if saldo <= 0 else 'Pago parcial'
    return {
        'total': total,
        'abonado': abonado,
        'saldo': max(0.0, saldo),
        'estado': estado,
        'pagos': pagos,
        'turno_estado': turno['estado'],
    }


def normalizar_patente(valor):
    return re.sub(r'[\s-]+', '', valor.strip().upper())


def validar_patente(valor):
    p = normalizar_patente(valor)
    if not re.match(r'^[A-Z0-9]{6,7}$', p):
        return None, 'La patente debe tener 6 o 7 caracteres alfanuméricos (ej: AA123BB o ABC123).'
    return p, None


def hora_a_minutos(hora_str):
    partes = hora_str.strip().split(':')
    if len(partes) != 2:
        raise ValueError('Formato de hora inválido')
    h, m = int(partes[0]), int(partes[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError('Hora fuera de rango')
    return h * 60 + m


def hay_superposicion(conn, fecha, hora_inicio, duracion_min, excluir_turno_id=None, excluir_reserva_id=None):
    nuevo_inicio = hora_a_minutos(hora_inicio)
    nuevo_fin = nuevo_inicio + int(duracion_min)

    q_turnos = '''
        SELECT t.id, t.hora, s.duracion
        FROM turnos t
        JOIN servicios s ON t.servicio_id = s.id
        WHERE t.fecha = ? AND t.estado NOT IN ('Cancelado', 'Finalizado')
    '''
    p_turnos = [fecha]
    if excluir_turno_id is not None:
        q_turnos += ' AND t.id != ?'
        p_turnos.append(excluir_turno_id)

    for t in conn.execute(q_turnos, p_turnos).fetchall():
        try:
            ini_ex = hora_a_minutos(t['hora'])
            fin_ex = ini_ex + int(t['duracion'])
            if nuevo_inicio < fin_ex and nuevo_fin > ini_ex:
                return True
        except ValueError:
            continue

    q_reservas = '''
        SELECT r.id, r.hora, s.duracion
        FROM reservas r
        JOIN servicios s ON r.servicio_id = s.id
        WHERE r.fecha = ? AND r.estado != 'Cancelado'
    '''
    p_reservas = [fecha]
    if excluir_reserva_id is not None:
        q_reservas += ' AND r.id != ?'
        p_reservas.append(excluir_reserva_id)

    for r in conn.execute(q_reservas, p_reservas).fetchall():
        try:
            ini_ex = hora_a_minutos(r['hora'])
            fin_ex = ini_ex + int(r['duracion'])
            if nuevo_inicio < fin_ex and nuevo_fin > ini_ex:
                return True
        except ValueError:
            continue

    return False

# ----- RUTAS DE AUTENTICACIÓN -----
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        
        conn = get_db()
        user = conn.execute('SELECT * FROM usuarios WHERE username = ? AND activo = 1', (username,)).fetchone()
        conn.close()
        
        if user and check_password_hash(user['password'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['rol'] = user['rol']
            return redirect(url_for('dashboard'))
        else:
            flash('Usuario o contraseña incorrectos', 'danger')
            
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

# ----- DECORADOR PARA PROTEGER RUTAS -----
from functools import wraps

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session or session.get('rol') not in ['administrador', 'dueno']:
            flash('Acceso denegado. Permisos insuficientes.', 'danger')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function

# ----- RUTAS PRINCIPALES -----
@app.route('/')
def index():
    return redirect(url_for('dashboard'))

@app.route('/dashboard')
@login_required
def dashboard():
    conn = get_db()
    today = datetime.now().strftime('%Y-%m-%d')
    
    # Resumen Dashboard
    turnos_hoy = conn.execute('SELECT COUNT(*) FROM turnos WHERE fecha = ? AND estado != "Cancelado"', (today,)).fetchone()[0]
    autos_atendidos = conn.execute('SELECT COUNT(*) FROM turnos WHERE fecha = ? AND estado = "Finalizado"', (today,)).fetchone()[0]
    ingresos = conn.execute('SELECT COALESCE(SUM(monto_abonado), 0) FROM pagos WHERE fecha LIKE ?', (today + '%',)).fetchone()[0]
    turnos_no_cancelados = conn.execute("SELECT id FROM turnos WHERE estado != 'Cancelado'").fetchall()
    pagos_pendientes = round(sum(resumen_turno(conn, t['id'])['saldo'] for t in turnos_no_cancelados), 2)
    
    # Nuevas métricas
    total_clientes = conn.execute('SELECT COUNT(*) FROM clientes').fetchone()[0]
    total_vehiculos = conn.execute('SELECT COUNT(*) FROM vehiculos').fetchone()[0]
    servicios_realizados = conn.execute('SELECT COUNT(*) FROM turnos WHERE estado = "Finalizado"').fetchone()[0]
    reservas_pendientes = conn.execute('SELECT COUNT(*) FROM reservas WHERE estado = "Pendiente"').fetchone()[0]
    
    # Próximos turnos
    proximos_turnos = conn.execute('''
        SELECT t.id, t.hora, c.nombre || ' ' || c.apellido AS cliente, v.patente, s.nombre AS servicio, t.estado
        FROM turnos t
        JOIN clientes c ON t.cliente_id = c.id
        JOIN vehiculos v ON t.vehiculo_id = v.id
        JOIN servicios s ON t.servicio_id = s.id
        WHERE t.fecha = ? AND t.estado != 'Cancelado'
        ORDER BY t.hora ASC
        LIMIT 5
    ''', (today,)).fetchall()
    
    # Últimos pagos
    ultimos_pagos = conn.execute('''
        SELECT p.id, p.monto_abonado, p.metodo_pago, c.nombre || ' ' || c.apellido AS cliente
        FROM pagos p
        JOIN turnos t ON p.turno_id = t.id
        JOIN clientes c ON t.cliente_id = c.id
        ORDER BY p.id DESC
        LIMIT 5
    ''').fetchall()

    # Últimas reservas online
    ultimas_reservas = conn.execute('''
        SELECT r.id, r.fecha, r.hora, r.cliente_nombre || ' ' || r.cliente_apellido AS cliente, s.nombre AS servicio
        FROM reservas r
        JOIN servicios s ON r.servicio_id = s.id
        WHERE r.estado = 'Pendiente'
        ORDER BY r.fecha ASC, r.hora ASC
        LIMIT 5
    ''').fetchall()
    
    # Datos para gráfico: Ingresos últimos 7 días
    siete_dias = []
    ingresos_siete_dias = []
    for i in range(6, -1, -1):
        dia = (datetime.now() - timedelta(days=i)).strftime('%Y-%m-%d')
        siete_dias.append(dia[5:]) # MM-DD
        ing = conn.execute('SELECT SUM(monto_abonado) FROM pagos WHERE fecha LIKE ?', (dia + '%',)).fetchone()[0] or 0
        ingresos_siete_dias.append(ing)

    # Servicios más solicitados para el dashboard
    servicios_top = conn.execute('''
        SELECT s.nombre, COUNT(t.id) as cantidad
        FROM turnos t
        JOIN servicios s ON t.servicio_id = s.id
        WHERE t.estado = "Finalizado"
        GROUP BY s.id
        ORDER BY cantidad DESC
        LIMIT 5
    ''').fetchall()
        
    conn.close()
    
    return render_template('dashboard.html', 
                           turnos_hoy=turnos_hoy, 
                           autos_atendidos=autos_atendidos, 
                           ingresos=ingresos, 
                           pagos_pendientes=pagos_pendientes,
                           total_clientes=total_clientes,
                           total_vehiculos=total_vehiculos,
                           servicios_realizados=servicios_realizados,
                           reservas_pendientes=reservas_pendientes,
                           proximos_turnos=proximos_turnos,
                           ultimos_pagos=ultimos_pagos,
                           ultimas_reservas=ultimas_reservas,
                           fechas_grafico=siete_dias,
                           ingresos_grafico=ingresos_siete_dias,
                           servicios_top=servicios_top)

# ----- MÓDULO CLIENTES -----
@app.route('/clientes')
@login_required
def clientes():
    buscar = request.args.get('buscar', '')
    conn = get_db()
    query = 'SELECT * FROM clientes WHERE activo = 1'
    params = []
    
    if buscar:
        query += ' AND (nombre LIKE ? OR apellido LIKE ? OR telefono LIKE ?)'
        params.extend([f'%{buscar}%', f'%{buscar}%', f'%{buscar}%'])
        
    clientes = conn.execute(query, params).fetchall()
    conn.close()
    return render_template('clientes.html', clientes=clientes, buscar=buscar)

@app.route('/cliente/nuevo', methods=['GET', 'POST'])
@login_required
def cliente_nuevo():
    if request.method == 'POST':
        nombre = request.form['nombre']
        apellido = request.form['apellido']
        telefono = request.form['telefono']
        email = request.form['email']
        direccion = request.form['direccion']
        
        conn = get_db()
        conn.execute('INSERT INTO clientes (nombre, apellido, telefono, email, direccion) VALUES (?, ?, ?, ?, ?)',
                     (nombre, apellido, telefono, email, direccion))
        conn.commit()
        conn.close()
        flash('Cliente registrado exitosamente.', 'success')
        return redirect(url_for('clientes'))
        
    return render_template('cliente_form.html', cliente=None)

@app.route('/cliente/<int:id>/editar', methods=['GET', 'POST'])
@login_required
def cliente_editar(id):
    conn = get_db()
    cliente = conn.execute('SELECT * FROM clientes WHERE id = ?', (id,)).fetchone()
    
    if request.method == 'POST':
        nombre = request.form['nombre']
        apellido = request.form['apellido']
        telefono = request.form['telefono']
        email = request.form['email']
        direccion = request.form['direccion']
        
        conn.execute('UPDATE clientes SET nombre=?, apellido=?, telefono=?, email=?, direccion=? WHERE id=?',
                     (nombre, apellido, telefono, email, direccion, id))
        conn.commit()
        conn.close()
        flash('Cliente actualizado correctamente.', 'success')
        return redirect(url_for('clientes'))
        
    conn.close()
    return render_template('cliente_form.html', cliente=cliente)

@app.route('/cliente/<int:id>/eliminar')
@login_required
def cliente_eliminar(id):
    conn = get_db()
    conn.execute('UPDATE clientes SET activo = 0 WHERE id = ?', (id,))
    conn.commit()
    conn.close()
    flash('Cliente dado de baja correctamente.', 'success')
    return redirect(url_for('clientes'))

@app.route('/cliente/<int:id>')
@login_required
def cliente_detalle(id):
    conn = get_db()
    cliente = conn.execute('SELECT * FROM clientes WHERE id = ?', (id,)).fetchone()
    vehiculos = conn.execute('SELECT * FROM vehiculos WHERE cliente_id = ?', (id,)).fetchall()
    
    turnos = conn.execute('''
        SELECT t.*, v.patente, s.nombre as servicio
        FROM turnos t 
        JOIN vehiculos v ON t.vehiculo_id = v.id 
        JOIN servicios s ON t.servicio_id = s.id 
        WHERE t.cliente_id = ? ORDER BY t.fecha DESC
    ''', (id,)).fetchall()
    
    conn.close()
    return render_template('cliente_detalle.html', cliente=cliente, vehiculos=vehiculos, turnos=turnos)

# ----- MÓDULO VEHÍCULOS -----
@app.route('/vehiculos')
@login_required
def vehiculos():
    buscar = request.args.get('buscar', '')
    conn = get_db()
    
    query = '''
        SELECT v.*, c.nombre, c.apellido 
        FROM vehiculos v 
        JOIN clientes c ON v.cliente_id = c.id
        WHERE v.activo = 1
    '''
    params = []
    
    if buscar:
        query += ' AND (v.patente LIKE ? OR c.nombre LIKE ? OR c.apellido LIKE ?)'
        params.extend([f'%{buscar}%', f'%{buscar}%', f'%{buscar}%'])
        
    vehiculos = conn.execute(query, params).fetchall()
    conn.close()
    return render_template('vehiculos.html', vehiculos=vehiculos, buscar=buscar)

@app.route('/vehiculo/nuevo', methods=['GET', 'POST'])
@login_required
def vehiculo_nuevo():
    conn = get_db()
    try:
        clientes = conn.execute('SELECT id, nombre, apellido FROM clientes').fetchall()
        if request.method == 'POST':
            cliente_id = request.form['cliente_id']
            marca = request.form['marca']
            modelo = request.form['modelo']
            patente_raw = request.form['patente']
            tipo = request.form['tipo']

            patente, err = validar_patente(patente_raw)
            if err:
                flash(err, 'danger')
                return render_template('vehiculo_form.html', vehiculo=None, clientes=clientes)

            try:
                conn.execute('INSERT INTO vehiculos (cliente_id, marca, modelo, patente, tipo) VALUES (?, ?, ?, ?, ?)',
                             (cliente_id, marca, modelo, patente, tipo))
                conn.commit()
                flash('Vehículo registrado correctamente.', 'success')
                return redirect(url_for('vehiculos'))
            except sqlite3.IntegrityError:
                conn.rollback()
                dueno = conn.execute(
                    'SELECT c.nombre, c.apellido FROM vehiculos v JOIN clientes c ON v.cliente_id = c.id WHERE v.patente = ?',
                    (patente,)
                ).fetchone()
                if dueno:
                    flash(f"La patente ya se encuentra registrada a nombre de {dueno['nombre']} {dueno['apellido']}.", 'danger')
                else:
                    flash('La patente ya existe registrada en el sistema.', 'danger')

        return render_template('vehiculo_form.html', vehiculo=None, clientes=clientes)
    finally:
        conn.close()

@app.route('/vehiculo/<int:id>/editar', methods=['GET', 'POST'])
@login_required
def vehiculo_editar(id):
    conn = get_db()
    try:
        vehiculo = conn.execute('SELECT * FROM vehiculos WHERE id = ?', (id,)).fetchone()
        if not vehiculo:
            flash('Vehículo no encontrado.', 'danger')
            return redirect(url_for('vehiculos'))
        clientes = conn.execute('SELECT id, nombre, apellido FROM clientes WHERE activo = 1').fetchall()

        if request.method == 'POST':
            cliente_id = request.form['cliente_id']
            marca = request.form['marca'].strip()
            modelo = request.form['modelo'].strip()
            patente_raw = request.form['patente']
            tipo = request.form['tipo']

            patente, err = validar_patente(patente_raw)
            if err:
                flash(err, 'danger')
                return render_template('vehiculo_form.html', vehiculo=vehiculo, clientes=clientes)

            duplicado = conn.execute(
                'SELECT v.id, c.nombre, c.apellido FROM vehiculos v JOIN clientes c ON v.cliente_id = c.id WHERE v.patente = ? AND v.id != ?',
                (patente, id)
            ).fetchone()
            if duplicado:
                flash(f"La patente ya se encuentra registrada a nombre de {duplicado['nombre']} {duplicado['apellido']}.", 'danger')
                return render_template('vehiculo_form.html', vehiculo=vehiculo, clientes=clientes)

            conn.execute(
                'UPDATE vehiculos SET cliente_id=?, marca=?, modelo=?, patente=?, tipo=? WHERE id=?',
                (cliente_id, marca, modelo, patente, tipo, id)
            )
            conn.commit()
            flash('Vehículo actualizado correctamente.', 'success')
            return redirect(url_for('vehiculos'))

        return render_template('vehiculo_form.html', vehiculo=vehiculo, clientes=clientes)
    finally:
        conn.close()


@app.route('/vehiculo/<int:id>/historial')
@login_required
def vehiculo_historial(id):
    conn = get_db()
    try:
        vehiculo = conn.execute(
            'SELECT v.*, c.nombre, c.apellido FROM vehiculos v JOIN clientes c ON v.cliente_id = c.id WHERE v.id = ?',
            (id,)
        ).fetchone()
        if not vehiculo:
            flash('Vehículo no encontrado.', 'danger')
            return redirect(url_for('vehiculos'))

        historial = conn.execute('''
            SELECT t.id, t.fecha, t.hora, t.estado, s.nombre AS servicio,
                   COALESCE(SUM(p.monto_abonado), 0) AS monto_cobrado
            FROM turnos t
            JOIN servicios s ON t.servicio_id = s.id
            LEFT JOIN pagos p ON p.turno_id = t.id
            WHERE t.vehiculo_id = ?
            GROUP BY t.id
            ORDER BY t.fecha DESC, t.hora DESC
        ''', (id,)).fetchall()
        return render_template('vehiculo_historial.html', vehiculo=vehiculo, historial=historial)
    finally:
        conn.close()


@app.route('/vehiculo/<int:id>/eliminar')
@login_required
def vehiculo_eliminar(id):
    conn = get_db()
    conn.execute('UPDATE vehiculos SET activo = 0 WHERE id = ?', (id,))
    conn.commit()
    conn.close()
    flash('Vehículo dado de baja correctamente.', 'success')
    return redirect(url_for('vehiculos'))

# ----- MÓDULO SERVICIOS -----
@app.route('/servicios')
@login_required
def servicios():
    conn = get_db()
    servicios = conn.execute('SELECT * FROM servicios').fetchall()
    conn.close()
    return render_template('servicios.html', servicios=servicios)

@app.route('/servicio/nuevo', methods=['GET', 'POST'])
@login_required
def servicio_nuevo():
    if request.method == 'POST':
        nombre = request.form['nombre']
        descripcion = request.form['descripcion']
        precio = request.form['precio']
        duracion = request.form['duracion']
        
        conn = get_db()
        conn.execute('INSERT INTO servicios (nombre, descripcion, precio, duracion) VALUES (?, ?, ?, ?)',
                     (nombre, descripcion, precio, duracion))
        conn.commit()
        conn.close()
        flash('Servicio creado correctamente.', 'success')
        return redirect(url_for('servicios'))
        
    return render_template('servicio_form.html', servicio=None)

@app.route('/servicio/<int:id>/editar', methods=['GET', 'POST'])
@login_required
def servicio_editar(id):
    conn = get_db()
    servicio = conn.execute('SELECT * FROM servicios WHERE id = ?', (id,)).fetchone()
    
    if request.method == 'POST':
        nombre = request.form['nombre']
        descripcion = request.form['descripcion']
        precio = request.form['precio']
        duracion = request.form['duracion']
        
        conn.execute('UPDATE servicios SET nombre=?, descripcion=?, precio=?, duracion=? WHERE id=?',
                     (nombre, descripcion, precio, duracion, id))
        conn.commit()
        conn.close()
        flash('Servicio actualizado correctamente.', 'success')
        return redirect(url_for('servicios'))
        
    conn.close()
    return render_template('servicio_form.html', servicio=servicio)

@app.route('/servicio/<int:id>/eliminar')
@login_required
def servicio_eliminar(id):
    conn = get_db()
    conn.execute('UPDATE servicios SET estado = 0 WHERE id = ?', (id,))
    conn.commit()
    conn.close()
    flash('Servicio dado de baja correctamente.', 'success')
    return redirect(url_for('servicios'))

# ----- MÓDULO TURNOS / AGENDA -----
@app.route('/turnos')
@login_required
def turnos():
    fecha_filtro = request.args.get('fecha', datetime.now().strftime('%Y-%m-%d'))
    conn = get_db()
    turnos = conn.execute('''
        SELECT t.*, c.nombre, c.apellido, c.telefono, v.marca, v.modelo, v.patente, s.nombre AS servicio, s.precio
        FROM turnos t
        JOIN clientes c ON t.cliente_id = c.id
        JOIN vehiculos v ON t.vehiculo_id = v.id
        JOIN servicios s ON t.servicio_id = s.id
        WHERE t.fecha = ?
        ORDER BY t.hora ASC
    ''', (fecha_filtro,)).fetchall()
    conn.close()
    return render_template('turnos.html', turnos=turnos, fecha_filtro=fecha_filtro)

@app.route('/turno/nuevo', methods=['GET', 'POST'])
@login_required
def turno_nuevo():
    conn = get_db()
    if request.method == 'POST':
        cliente_id = request.form['cliente_id']
        vehiculo_id = request.form['vehiculo_id']
        servicio_id = request.form['servicio_id']
        fecha = request.form['fecha']
        hora = request.form['hora']
        observaciones = request.form['observaciones']
        
        servicio = conn.execute('SELECT duracion FROM servicios WHERE id = ?', (servicio_id,)).fetchone()
        duracion = int(servicio['duracion']) if servicio else 30

        # Validar superposición de turnos por duración
        if hay_superposicion(conn, fecha, hora, duracion):
            flash('El horario seleccionado ya está ocupado. Por favor, seleccione otro horario.', 'danger')
        else:
            conn.execute('''
                INSERT INTO turnos (cliente_id, vehiculo_id, servicio_id, fecha, hora, estado, observaciones)
                VALUES (?, ?, ?, ?, ?, 'Pendiente', ?)
            ''', (cliente_id, vehiculo_id, servicio_id, fecha, hora, observaciones))
            conn.commit()
            conn.close()
            flash('Turno registrado exitosamente.', 'success')
            return redirect(url_for('turnos', fecha=fecha))
            
    clientes = conn.execute('SELECT id, nombre, apellido FROM clientes').fetchall()
    servicios = conn.execute('SELECT id, nombre, duracion FROM servicios WHERE estado = 1').fetchall()
    # Traer todos los vehiculos para armar la relacion en frontend
    vehiculos = conn.execute('SELECT id, cliente_id, marca, modelo, patente FROM vehiculos').fetchall()
    
    conn.close()
    return render_template('turno_form.html', turno=None, clientes=clientes, servicios=servicios, vehiculos=vehiculos)

@app.route('/turno/<int:id>/estado/<estado>')
@login_required
def turno_cambiar_estado(id, estado):
    conn = get_db()
    conn.execute('UPDATE turnos SET estado = ? WHERE id = ?', (estado, id))
    conn.commit()
    conn.close()
    flash(f'Estado del turno actualizado a {estado}.', 'info')
    return redirect(url_for('turnos'))

# ----- MÓDULO PAGOS -----
@app.route('/pagos')
@login_required
def pagos():
    conn = get_db()
    try:
        turnos_con_pagos = conn.execute('''
            SELECT t.id AS turno_id, t.fecha AS turno_fecha, t.hora AS turno_hora,
                   c.nombre, c.apellido, MAX(p.id) AS ultimo_pago_id
            FROM pagos p
            JOIN turnos t ON p.turno_id = t.id
            JOIN clientes c ON t.cliente_id = c.id
            GROUP BY t.id
            ORDER BY ultimo_pago_id DESC
        ''').fetchall()

        pagos_agrupados = []
        for row in turnos_con_pagos:
            res = resumen_turno(conn, row['turno_id'])
            ultimo = res['pagos'][-1]
            primero = res['pagos'][0]
            pagos_agrupados.append({
                'turno_id': row['turno_id'],
                'turno_fecha': row['turno_fecha'],
                'turno_hora': row['turno_hora'],
                'nombre': row['nombre'],
                'apellido': row['apellido'],
                'total': res['total'],
                'abonado': res['abonado'],
                'saldo': res['saldo'],
                'estado': res['estado'],
                'turno_estado': res['turno_estado'],
                'ultimo_pago_id': ultimo['id'],
                'ultimo_metodo': ultimo['metodo_pago'],
                'tipo_ajuste': primero['tipo_ajuste'],
                'porcentaje_ajuste': primero['porcentaje_ajuste'],
                'cobros': res['pagos'],
            })
    finally:
        conn.close()
    return render_template('pagos.html', pagos=pagos_agrupados)

@app.route('/pago/nuevo/<int:turno_id>', methods=['GET', 'POST'])
@login_required
def pago_nuevo(turno_id):
    conn = get_db()
    turno = conn.execute('''
        SELECT t.*, c.nombre, c.apellido, v.patente, s.nombre AS servicio_nombre, s.precio
        FROM turnos t
        JOIN clientes c ON t.cliente_id = c.id
        JOIN vehiculos v ON t.vehiculo_id = v.id
        JOIN servicios s ON t.servicio_id = s.id
        WHERE t.id = ?
    ''', (turno_id,)).fetchone()

    res = resumen_turno(conn, turno_id)
    if not res:
        flash('Turno no encontrado.', 'danger')
        conn.close()
        return redirect(url_for('pagos'))

    if res['turno_estado'] == 'Cancelado':
        flash('No se pueden registrar cobros para un turno cancelado.', 'danger')
        conn.close()
        return redirect(url_for('turnos'))

    abonado_previo = res['abonado']
    saldo_disponible = res['saldo']
    pagos_previos = res['pagos']

    if saldo_disponible <= 0:
        flash('Este turno ya se encuentra completamente saldado.', 'warning')
        conn.close()
        return redirect(url_for('pagos'))

    if request.method == 'POST':
        try:
            monto_abonado = float(request.form.get('monto_abonado', '').strip().replace(',', '.'))
        except ValueError:
            flash('Ingresá un monto válido.', 'danger')
            conn.close()
            return render_template('pago_form.html', turno=turno)

        if monto_abonado <= 0:
            flash('El monto debe ser mayor que 0.', 'danger')
            conn.close()
            return render_template('pago_form.html', turno=turno)

        metodo_pago = request.form['metodo_pago']
        
        subtotal = turno['precio']
        tipo_ajuste = request.form.get('tipo_ajuste')
        
        try:
            porcentaje_ajuste = float(request.form.get('porcentaje_ajuste') or 0)
        except ValueError:
            porcentaje_ajuste = 0
            
        monto_ajuste = 0
        monto_total = subtotal

        if pagos_previos:
            monto_total = res['total']
            subtotal = float(turno['precio'])
            tipo_ajuste = None
            porcentaje_ajuste = 0
            monto_ajuste = 0
            if monto_abonado > saldo_disponible:
                flash(f'El monto ingresado (${monto_abonado:.2f}) supera el saldo pendiente (${saldo_disponible:.2f}).', 'danger')
                conn.close()
                return render_template('pago_form.html', turno=turno, saldo_disponible=saldo_disponible, abonado_previo=abonado_previo)
            saldo_pendiente = round(saldo_disponible - monto_abonado, 2)
        else:
            if tipo_ajuste == 'descuento':
                if porcentaje_ajuste > 100 or porcentaje_ajuste < 0:
                    flash('El descuento debe estar entre 0% y 100%.', 'danger')
                    conn.close()
                    return render_template('pago_form.html', turno=turno, saldo_disponible=saldo_disponible, abonado_previo=abonado_previo)
                monto_ajuste = subtotal * (porcentaje_ajuste / 100)
                monto_total = subtotal - monto_ajuste
            elif tipo_ajuste == 'aumento':
                if porcentaje_ajuste < 0:
                    flash('El aumento no puede ser negativo.', 'danger')
                    conn.close()
                    return render_template('pago_form.html', turno=turno, saldo_disponible=saldo_disponible, abonado_previo=abonado_previo)
                monto_ajuste = subtotal * (porcentaje_ajuste / 100)
                monto_total = subtotal + monto_ajuste
            else:
                tipo_ajuste = None
                porcentaje_ajuste = 0

            if monto_total < 0:
                flash('El total final no puede ser negativo.', 'danger')
                conn.close()
                return render_template('pago_form.html', turno=turno, saldo_disponible=saldo_disponible, abonado_previo=abonado_previo)

            if monto_abonado > monto_total:
                flash(f'El monto ingresado (${monto_abonado:.2f}) supera el total (${monto_total:.2f}).', 'danger')
                conn.close()
                return render_template('pago_form.html', turno=turno, saldo_disponible=saldo_disponible, abonado_previo=abonado_previo)

            saldo_pendiente = round(monto_total - monto_abonado, 2)

        estado = 'Pagado' if saldo_pendiente <= 0 else 'Pago parcial'
        
        conn.execute('''
            INSERT INTO pagos (turno_id, monto_total, monto_abonado, saldo_pendiente, metodo_pago, estado, subtotal, tipo_ajuste, porcentaje_ajuste, monto_ajuste)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (turno_id, monto_total, monto_abonado, saldo_pendiente, metodo_pago, estado, subtotal, tipo_ajuste, porcentaje_ajuste, monto_ajuste))
        
        # Opcional: Actualizar estado del turno
        if estado == 'Pagado':
            conn.execute('UPDATE turnos SET estado = "Finalizado" WHERE id = ?', (turno_id,))
            
        conn.commit()
        conn.close()
        flash('Pago registrado exitosamente.', 'success')
        return redirect(url_for('pagos'))
        
    conn.close()
    return render_template('pago_form.html', turno=turno, saldo_disponible=saldo_disponible, abonado_previo=abonado_previo)

@app.route('/comprobante/<int:pago_id>')
@login_required
def comprobante(pago_id):
    conn = get_db()
    pago = conn.execute('''
        SELECT p.*, t.fecha as turno_fecha, t.hora as turno_hora, 
               c.nombre, c.apellido, v.patente, s.nombre AS servicio_nombre
        FROM pagos p
        JOIN turnos t ON p.turno_id = t.id
        JOIN clientes c ON t.cliente_id = c.id
        JOIN vehiculos v ON t.vehiculo_id = v.id
        JOIN servicios s ON t.servicio_id = s.id
        WHERE p.id = ?
    ''', (pago_id,)).fetchone()
    
    resumen = resumen_turno(conn, pago['turno_id']) if pago else None
    config = conn.execute('SELECT * FROM configuracion').fetchall()
    config_dict = {row['clave']: row['valor'] for row in config}
    conn.close()
    
    return render_template('comprobante.html', pago=pago, resumen=resumen, config=config_dict)

# ----- MÓDULO REPORTES -----
@app.route('/reportes')
@admin_required
def reportes():
    periodo = request.args.get('periodo', 'diario')
    fecha_sel = request.args.get('fecha', datetime.now().strftime('%Y-%m-%d'))
    mes_sel = request.args.get('mes', datetime.now().strftime('%Y-%m'))

    if periodo == 'mensual':
        try:
            dt_inicio = datetime.strptime(mes_sel + '-01', '%Y-%m-%d')
        except ValueError:
            mes_sel = datetime.now().strftime('%Y-%m')
            dt_inicio = datetime.strptime(mes_sel + '-01', '%Y-%m-%d')
        if dt_inicio.month == 12:
            dt_fin = dt_inicio.replace(year=dt_inicio.year + 1, month=1)
        else:
            dt_fin = dt_inicio.replace(month=dt_inicio.month + 1)
    else:
        periodo = 'diario'
        try:
            dt_inicio = datetime.strptime(fecha_sel, '%Y-%m-%d')
        except ValueError:
            fecha_sel = datetime.now().strftime('%Y-%m-%d')
            dt_inicio = datetime.strptime(fecha_sel, '%Y-%m-%d')
        dt_fin = dt_inicio + timedelta(days=1)

    inicio_str = dt_inicio.strftime('%Y-%m-%d')
    fin_str = dt_fin.strftime('%Y-%m-%d')

    conn = get_db()
    try:
        total_recaudado = conn.execute(
            'SELECT COALESCE(SUM(monto_abonado), 0) FROM pagos WHERE fecha >= ? AND fecha < ?',
            (inicio_str, fin_str),
        ).fetchone()[0]

        autos_atendidos = conn.execute(
            "SELECT COUNT(*) FROM turnos WHERE estado = 'Finalizado' AND fecha >= ? AND fecha < ?",
            (inicio_str, fin_str),
        ).fetchone()[0]

        servicios_top = conn.execute('''
            SELECT s.nombre, COUNT(t.id) as cantidad
            FROM turnos t
            JOIN servicios s ON t.servicio_id = s.id
            WHERE t.estado = 'Finalizado' AND t.fecha >= ? AND t.fecha < ?
            GROUP BY s.id
            ORDER BY cantidad DESC
            LIMIT 5
        ''', (inicio_str, fin_str)).fetchall()
    finally:
        conn.close()

    return render_template(
        'reportes.html',
        total_recaudado=total_recaudado,
        autos_atendidos=autos_atendidos,
        servicios_top=servicios_top,
        periodo=periodo,
        fecha_sel=fecha_sel,
        mes_sel=mes_sel,
    )

# ----- MÓDULO USUARIOS (Admin CRUD completo, Dueño solo lectura) -----
@app.route('/usuarios')
@login_required
def usuarios():
    if session.get('rol') not in ('administrador', 'dueno'):
        flash('Acceso denegado. Permisos insuficientes.', 'danger')
        return redirect(url_for('dashboard'))
    conn = get_db()
    usuarios = conn.execute('SELECT id, username, rol, activo FROM usuarios').fetchall()
    conn.close()
    return render_template('usuarios.html', usuarios=usuarios)

@app.route('/usuario/nuevo', methods=['GET', 'POST'])
@login_required
def usuario_nuevo():
    if session.get('rol') != 'administrador':
        flash('Acceso denegado. Solo el administrador puede crear usuarios.', 'danger')
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        rol = request.form['rol']
        if rol not in ('administrador', 'empleado', 'dueno'):
            flash('Rol inválido.', 'danger')
            return render_template('usuario_form.html', usuario=None, es_nuevo=True)

        conn = get_db()
        try:
            conn.execute('INSERT INTO usuarios (username, password, rol, activo) VALUES (?, ?, ?, 1)',
                         (username, generate_password_hash(password), rol))
            conn.commit()
            flash('Usuario creado exitosamente.', 'success')
            return redirect(url_for('usuarios'))
        except sqlite3.IntegrityError:
            flash('El nombre de usuario ya existe.', 'danger')
        finally:
            conn.close()

    return render_template('usuario_form.html', usuario=None, es_nuevo=True)

@app.route('/usuario/<int:id>/editar', methods=['GET', 'POST'])
@login_required
def usuario_editar(id):
    if session.get('rol') != 'administrador':
        flash('Acceso denegado. Solo el administrador puede editar usuarios.', 'danger')
        return redirect(url_for('dashboard'))
    conn = get_db()
    try:
        usuario = conn.execute('SELECT id, username, rol, activo FROM usuarios WHERE id = ?', (id,)).fetchone()
        if not usuario:
            flash('Usuario no encontrado.', 'danger')
            return redirect(url_for('usuarios'))

        if request.method == 'POST':
            rol = request.form.get('rol', '').strip()
            activo = 1 if request.form.get('activo') == '1' else 0
            password = request.form.get('password', '')

            if rol not in ('administrador', 'empleado', 'dueno'):
                flash('Rol inválido.', 'danger')
                return render_template('usuario_form.html', usuario=usuario, es_nuevo=False)

            if password:
                conn.execute('UPDATE usuarios SET rol = ?, activo = ?, password = ? WHERE id = ?',
                             (rol, activo, generate_password_hash(password), id))
            else:
                conn.execute('UPDATE usuarios SET rol = ?, activo = ? WHERE id = ?',
                             (rol, activo, id))
            conn.commit()
            flash('Usuario actualizado correctamente.', 'success')
            return redirect(url_for('usuarios'))
    finally:
        conn.close()

    return render_template('usuario_form.html', usuario=usuario, es_nuevo=False)

@app.route('/usuario/<int:id>/eliminar', methods=['POST'])
@login_required
def usuario_eliminar(id):
    if session.get('rol') != 'administrador':
        flash('Acceso denegado. Solo el administrador puede eliminar usuarios.', 'danger')
        return redirect(url_for('dashboard'))
    if id == session.get('user_id'):
        flash('No podés dar de baja tu propio usuario en sesión.', 'danger')
        return redirect(url_for('usuarios'))
    conn = get_db()
    try:
        conn.execute('UPDATE usuarios SET activo = 0 WHERE id = ?', (id,))
        conn.commit()
        flash('Usuario dado de baja correctamente.', 'success')
    finally:
        conn.close()
    return redirect(url_for('usuarios'))

# ----- RESERVA ONLINE PÚBLICA -----
@app.route('/reserva_online', methods=['GET', 'POST'])
def reserva_online():
    conn = get_db()
    try:
        if request.method == 'POST':
            cliente_nombre = request.form['cliente_nombre'].strip()
            cliente_apellido = request.form['cliente_apellido'].strip()
            cliente_telefono = request.form['cliente_telefono'].strip()
            vehiculo_marca = request.form['vehiculo_marca'].strip()
            vehiculo_modelo = request.form['vehiculo_modelo'].strip()
            patente_raw = request.form['vehiculo_patente']
            servicio_id = request.form['servicio_id']
            fecha = request.form['fecha']
            hora = request.form['hora']

            vehiculo_patente, err = validar_patente(patente_raw)
            if err:
                flash(err, 'danger')
            else:
                servicio = conn.execute('SELECT duracion FROM servicios WHERE id = ?', (servicio_id,)).fetchone()
                duracion = int(servicio['duracion']) if servicio else 30

                if hay_superposicion(conn, fecha, hora, duracion):
                    flash('El horario seleccionado ya está ocupado. Intente con otro.', 'danger')
                else:
                    conn.execute('''
                        INSERT INTO reservas (cliente_nombre, cliente_apellido, cliente_telefono, vehiculo_marca, vehiculo_modelo, vehiculo_patente, servicio_id, fecha, hora)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (cliente_nombre, cliente_apellido, cliente_telefono, vehiculo_marca, vehiculo_modelo, vehiculo_patente, servicio_id, fecha, hora))
                    conn.commit()
                    return render_template('reserva_exitosa.html',
                                           nombre=cliente_nombre,
                                           fecha=fecha, hora=hora)

        servicios = conn.execute('SELECT * FROM servicios WHERE estado = 1').fetchall()
        return render_template('reserva_online.html', servicios=servicios)
    finally:
        conn.close()


@app.route('/reservas')
@login_required
def reservas_list():
    if session.get('rol') not in ['empleado', 'administrador']:
        flash('Acceso denegado. Permisos insuficientes.', 'danger')
        return redirect(url_for('dashboard'))

    conn = get_db()
    try:
        reservas = conn.execute('''
            SELECT r.*, s.nombre AS servicio
            FROM reservas r
            JOIN servicios s ON r.servicio_id = s.id
            ORDER BY r.fecha ASC, r.hora ASC
        ''').fetchall()
    finally:
        conn.close()
    return render_template('reservas.html', reservas=reservas)


@app.route('/reserva/<int:id>/rechazar', methods=['POST'])
@login_required
def reserva_rechazar(id):
    if session.get('rol') not in ['empleado', 'administrador']:
        flash('Acceso denegado. Permisos insuficientes.', 'danger')
        return redirect(url_for('dashboard'))

    conn = get_db()
    try:
        reserva = conn.execute('SELECT estado FROM reservas WHERE id = ?', (id,)).fetchone()
        if not reserva:
            flash('Reserva no encontrada.', 'danger')
            return redirect(url_for('reservas_list'))
        conn.execute("UPDATE reservas SET estado = 'Cancelado' WHERE id = ?", (id,))
        conn.commit()
        flash(f'Reserva #{id} rechazada.', 'info')
    finally:
        conn.close()
    return redirect(url_for('reservas_list'))


@app.route('/reserva/<int:id>/aprobar', methods=['GET', 'POST'])
@login_required
def reserva_aprobar(id):
    if session.get('rol') not in ['empleado', 'administrador']:
        flash('Acceso denegado. Permisos insuficientes.', 'danger')
        return redirect(url_for('dashboard'))

    conn = get_db()
    try:
        reserva = conn.execute('''
            SELECT r.*, s.nombre AS servicio_nombre, s.duracion
            FROM reservas r
            JOIN servicios s ON r.servicio_id = s.id
            WHERE r.id = ?
        ''', (id,)).fetchone()

        if not reserva:
            flash('Reserva no encontrada.', 'danger')
            return redirect(url_for('reservas_list'))

        if reserva['estado'] != 'Pendiente':
            flash('Solo se pueden aprobar reservas en estado Pendiente.', 'warning')
            return redirect(url_for('reservas_list'))

        if hay_superposicion(conn, reserva['fecha'], reserva['hora'], int(reserva['duracion']), excluir_reserva_id=id):
            flash('El horario ya no está libre para la duración del servicio.', 'danger')
            return redirect(url_for('reservas_list'))

        cliente_existente = conn.execute(
            'SELECT * FROM clientes WHERE LOWER(nombre) = LOWER(?) AND LOWER(apellido) = LOWER(?) AND telefono = ?',
            (reserva['cliente_nombre'], reserva['cliente_apellido'], reserva['cliente_telefono'])
        ).fetchone()

        patente_norm = normalizar_patente(reserva['vehiculo_patente'])
        vehiculo_existente = conn.execute('SELECT * FROM vehiculos WHERE patente = ?', (patente_norm,)).fetchone()

        if vehiculo_existente and (not cliente_existente or vehiculo_existente['cliente_id'] != cliente_existente['id']):
            flash('La patente de la reserva ya pertenece a otro cliente registrado.', 'danger')
            return redirect(url_for('reservas_list'))

        if request.method == 'POST':
            try:
                if hay_superposicion(conn, reserva['fecha'], reserva['hora'], int(reserva['duracion']), excluir_reserva_id=id):
                    flash('El horario ya no está libre para la duración del servicio.', 'danger')
                    return redirect(url_for('reservas_list'))

                if cliente_existente:
                    cliente_id = cliente_existente['id']
                else:
                    email = request.form.get('email', '').strip()
                    direccion = request.form.get('direccion', '').strip()
                    cur_c = conn.execute(
                        'INSERT INTO clientes (nombre, apellido, telefono, email, direccion) VALUES (?, ?, ?, ?, ?)',
                        (reserva['cliente_nombre'], reserva['cliente_apellido'], reserva['cliente_telefono'], email, direccion)
                    )
                    cliente_id = cur_c.lastrowid

                if vehiculo_existente:
                    if vehiculo_existente['cliente_id'] != cliente_id:
                        raise ValueError('La patente pertenece a otro cliente.')
                    vehiculo_id = vehiculo_existente['id']
                else:
                    cur_v = conn.execute(
                        "INSERT INTO vehiculos (cliente_id, marca, modelo, patente, tipo) VALUES (?, ?, ?, ?, 'Auto')",
                        (cliente_id, reserva['vehiculo_marca'], reserva['vehiculo_modelo'], patente_norm)
                    )
                    vehiculo_id = cur_v.lastrowid

                conn.execute(
                    "INSERT INTO turnos (cliente_id, vehiculo_id, servicio_id, fecha, hora, estado, observaciones) VALUES (?, ?, ?, ?, ?, 'Pendiente', ?)",
                    (cliente_id, vehiculo_id, reserva['servicio_id'], reserva['fecha'], reserva['hora'], f"Originado de reserva online #{id}")
                )
                conn.execute("UPDATE reservas SET estado = 'Aprobada' WHERE id = ?", (id,))
                conn.commit()
                flash(f'Reserva #{id} aprobada y turno creado correctamente.', 'success')
                return redirect(url_for('reservas_list'))
            except Exception as e:
                conn.rollback()
                flash(f'No se pudo aprobar la reserva: {str(e)}', 'danger')
                return redirect(url_for('reservas_list'))

        return render_template('reserva_aprobar.html', reserva=reserva, cliente_existente=cliente_existente)
    finally:
        conn.close()

# ----- MÓDULO PRESUPUESTOS -----
@app.route('/presupuestos')
@login_required
def presupuestos():
    conn = get_db()
    presupuestos_list = conn.execute('''
        SELECT p.*, c.nombre, c.apellido, v.patente 
        FROM presupuestos p 
        JOIN clientes c ON p.cliente_id = c.id 
        JOIN vehiculos v ON p.vehiculo_id = v.id
        ORDER BY p.id DESC
    ''').fetchall()
    conn.close()
    return render_template('presupuestos.html', presupuestos=presupuestos_list)

@app.route('/presupuesto/nuevo', methods=['GET', 'POST'])
@login_required
def presupuesto_nuevo():
    conn = get_db()
    if request.method == 'POST':
        cliente_id = request.form['cliente_id']
        vehiculo_id = request.form['vehiculo_id']
        servicios_ids = request.form.getlist('servicios')
        
        if not servicios_ids:
            flash('Debe seleccionar al menos un servicio.', 'danger')
            return redirect(url_for('presupuesto_nuevo'))
            
        # Calcular total
        total = 0
        servicios_data = []
        for s_id in servicios_ids:
            servicio = conn.execute('SELECT precio FROM servicios WHERE id = ?', (s_id,)).fetchone()
            total += servicio['precio']
            servicios_data.append((s_id, servicio['precio']))
            
        # Insertar presupuesto
        cur = conn.cursor()
        cur.execute('INSERT INTO presupuestos (cliente_id, vehiculo_id, total) VALUES (?, ?, ?)', (cliente_id, vehiculo_id, total))
        presupuesto_id = cur.lastrowid
        
        # Insertar detalle
        for s_id, precio in servicios_data:
            cur.execute('INSERT INTO presupuesto_detalle (presupuesto_id, servicio_id, precio) VALUES (?, ?, ?)', (presupuesto_id, s_id, precio))
            
        conn.commit()
        conn.close()
        flash('Presupuesto generado correctamente.', 'success')
        return redirect(url_for('presupuesto_ver', id=presupuesto_id))
        
    clientes = conn.execute('SELECT id, nombre, apellido FROM clientes').fetchall()
    vehiculos = conn.execute('SELECT id, cliente_id, marca, modelo, patente FROM vehiculos').fetchall()
    servicios = conn.execute('SELECT * FROM servicios WHERE estado = 1').fetchall()
    conn.close()
    return render_template('presupuesto_form.html', clientes=clientes, vehiculos=vehiculos, servicios=servicios)

@app.route('/presupuesto/<int:id>')
@login_required
def presupuesto_ver(id):
    conn = get_db()
    presupuesto = conn.execute('''
        SELECT p.*, c.nombre, c.apellido, c.telefono, c.email, v.marca, v.modelo, v.patente 
        FROM presupuestos p 
        JOIN clientes c ON p.cliente_id = c.id 
        JOIN vehiculos v ON p.vehiculo_id = v.id
        WHERE p.id = ?
    ''', (id,)).fetchone()
    
    detalles = conn.execute('''
        SELECT pd.*, s.nombre as servicio_nombre
        FROM presupuesto_detalle pd
        JOIN servicios s ON pd.servicio_id = s.id
        WHERE pd.presupuesto_id = ?
    ''', (id,)).fetchall()
    
    config = conn.execute('SELECT * FROM configuracion').fetchall()
    config_dict = {row['clave']: row['valor'] for row in config}
    
    conn.close()
    return render_template('presupuesto_detalle.html', presupuesto=presupuesto, detalles=detalles, config=config_dict)

# ----- MÓDULO CONFIGURACIÓN -----
@app.route('/configuracion', methods=['GET', 'POST'])
@admin_required
def configuracion():
    conn = get_db()
    
    if request.method == 'POST':
        nombre_lavadero = request.form['nombre_lavadero']
        horario_apertura = request.form['horario_apertura']
        horario_cierre = request.form['horario_cierre']
        
        conn.execute('INSERT OR REPLACE INTO configuracion (clave, valor) VALUES (?, ?)', ('nombre_lavadero', nombre_lavadero))
        conn.execute('INSERT OR REPLACE INTO configuracion (clave, valor) VALUES (?, ?)', ('horario_apertura', horario_apertura))
        conn.execute('INSERT OR REPLACE INTO configuracion (clave, valor) VALUES (?, ?)', ('horario_cierre', horario_cierre))
        
        conn.commit()
        flash('Configuración actualizada correctamente.', 'success')
        
    config = conn.execute('SELECT * FROM configuracion').fetchall()
    config_dict = {row['clave']: row['valor'] for row in config}
    conn.close()
    
    return render_template('configuracion.html', config=config_dict)

if __name__ == '__main__':
    app.run(debug=True)
