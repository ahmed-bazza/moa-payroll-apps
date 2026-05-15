
from __future__ import annotations

import csv, io, os, shutil, sqlite3
from datetime import datetime, date
from functools import wraps
from pathlib import Path
from typing import Any
from flask import Flask, Response, flash, g, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

CLINIC_NAME = 'Medicine Place'
CLINIC_SLUG = 'medicine-place'
PORT = 5055
STAFF_NAMES = ['Ifrah', 'Raheema', 'Maria', 'Annie']
DEFAULT_STAFF_PIN = '1111'
DEFAULT_ADMIN_PIN = '9001'
ADMIN_NAME = CLINIC_NAME + ' Admin'

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / 'data'
BACKUP_DIR = APP_DIR / 'backups'
DB_PATH = DATA_DIR / (CLINIC_SLUG + '.sqlite3')

app = Flask(__name__)
app.secret_key = os.environ.get('MOA_HOURS_SECRET_KEY', 'change-this-secret-before-real-use-' + CLINIC_SLUG)


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()

def parse_dt(v: str | None) -> datetime | None:
    if not v: return None
    try: return datetime.fromisoformat(v.strip())
    except Exception: return None

def html_dt(v: str | None) -> str:
    d = parse_dt(v)
    return d.strftime('%Y-%m-%dT%H:%M:%S') if d else ''

def display_dt(v: str | None) -> str:
    d = parse_dt(v)
    return d.strftime('%Y-%m-%d %I:%M:%S %p') if d else '—'

def hours_between(a: str | None, b: str | None) -> float:
    s, e = parse_dt(a), parse_dt(b)
    if not s or not e: return 0.0
    return max(0.0, (e - s).total_seconds() / 3600.0)

def row_hours(r: sqlite3.Row | dict[str, Any], live: bool = False) -> float:
    end = r['check_out_at'] or (now_iso() if live else None)
    return hours_between(r['check_in_at'], end)

def row_gross(r: sqlite3.Row | dict[str, Any], live: bool = False) -> float:
    return row_hours(r, live) * float(r['hourly_rate'] or 0)

def money(x: float) -> str:
    return '${:,.2f}'.format(float(x or 0))

def get_db() -> sqlite3.Connection:
    if 'db' not in g:
        DATA_DIR.mkdir(exist_ok=True)
        BACKUP_DIR.mkdir(exist_ok=True)
        db = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('PRAGMA journal_mode = WAL')
        db.execute('PRAGMA synchronous = FULL')
        g.db = db
    return g.db

@app.teardown_appcontext
def close_db(_exc=None):
    db = g.pop('db', None)
    if db is not None: db.close()

def one(sql: str, args: tuple[Any, ...] = ()) -> sqlite3.Row | None:
    return get_db().execute(sql, args).fetchone()

def all_rows(sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    return get_db().execute(sql, args).fetchall()

def hash_pin(pin: str) -> str:
    return generate_password_hash(str(pin), method='pbkdf2:sha256')

def init_db() -> None:
    db = get_db()
    db.executescript('''
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL,
      role TEXT NOT NULL CHECK(role IN ('staff','admin')),
      pin_hash TEXT NOT NULL,
      hourly_rate REAL NOT NULL DEFAULT 0,
      active INTEGER NOT NULL DEFAULT 1,
      created_at TEXT NOT NULL,
      UNIQUE(name, role)
    );
    CREATE TABLE IF NOT EXISTS shifts(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      user_id INTEGER NOT NULL REFERENCES users(id),
      check_in_at TEXT NOT NULL,
      check_out_at TEXT,
      hourly_rate REAL NOT NULL DEFAULT 0,
      staff_note TEXT NOT NULL DEFAULT '',
      admin_note TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','completed','void')),
      reviewed INTEGER NOT NULL DEFAULT 0,
      paid_cycle_id INTEGER,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS events(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      user_id INTEGER NOT NULL REFERENCES users(id),
      shift_id INTEGER REFERENCES shifts(id),
      event_type TEXT NOT NULL,
      event_time TEXT NOT NULL,
      note TEXT NOT NULL DEFAULT '',
      source_ip TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS corrections(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      shift_id INTEGER NOT NULL REFERENCES shifts(id),
      admin_user_id INTEGER REFERENCES users(id),
      field_name TEXT NOT NULL,
      old_value TEXT NOT NULL DEFAULT '',
      new_value TEXT NOT NULL DEFAULT '',
      reason TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS payment_cycles(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      period_end TEXT NOT NULL,
      paid_at TEXT NOT NULL,
      paid_by_user_id INTEGER REFERENCES users(id),
      note TEXT NOT NULL DEFAULT '',
      total_hours REAL NOT NULL DEFAULT 0,
      total_gross REAL NOT NULL DEFAULT 0
    );
    ''')
    if not one("SELECT id FROM users WHERE role='admin'"):
        db.execute("INSERT INTO users(name,role,pin_hash,hourly_rate,created_at) VALUES(?, 'admin', ?, 0, ?)", (ADMIN_NAME, hash_pin(DEFAULT_ADMIN_PIN), now_iso()))
    wanted = set(STAFF_NAMES)
    for name in STAFF_NAMES:
        if not one("SELECT id FROM users WHERE name=? AND role='staff'", (name,)):
            db.execute("INSERT INTO users(name,role,pin_hash,hourly_rate,created_at) VALUES(?, 'staff', ?, 0, ?)", (name, hash_pin(DEFAULT_STAFF_PIN), now_iso()))
        else:
            db.execute("UPDATE users SET active=1 WHERE name=? AND role='staff'", (name,))
    for u in all_rows("SELECT id,name FROM users WHERE role='staff'"):
        if u['name'] not in wanted:
            db.execute('UPDATE users SET active=0 WHERE id=?', (u['id'],))
    db.commit()

@app.before_request
def before_request():
    init_db()

@app.template_filter('dt')
def _dt(v): return display_dt(v)
@app.template_filter('html_dt')
def _html(v): return html_dt(v)
@app.template_filter('cad')
def _cad(v): return money(v)
@app.template_filter('h2')
def _h2(v): return '{:.2f}'.format(float(v or 0))

def current_user() -> sqlite3.Row | None:
    uid = session.get('user_id')
    if not uid: return None
    return one('SELECT * FROM users WHERE id=? AND active=1', (uid,))

def require_login(fn):
    @wraps(fn)
    def w(*args, **kwargs):
        if not current_user(): return redirect(url_for('login'))
        return fn(*args, **kwargs)
    return w

def require_admin(fn):
    @wraps(fn)
    def w(*args, **kwargs):
        u = current_user()
        if not u or u['role'] != 'admin':
            flash('Admin PIN required.', 'warn')
            return redirect(url_for('login'))
        return fn(*args, **kwargs)
    return w

def active_staff() -> list[sqlite3.Row]:
    return all_rows("SELECT * FROM users WHERE role='staff' AND active=1 ORDER BY name")

def open_shift(uid: int) -> sqlite3.Row | None:
    return one("SELECT * FROM shifts WHERE user_id=? AND status='open' ORDER BY check_in_at DESC LIMIT 1", (uid,))

def shift_out(r: sqlite3.Row, live=False) -> dict[str, Any]:
    d = dict(r)
    d['hours'] = row_hours(r, live)
    d['gross'] = row_gross(r, live)
    return d

def add_event(uid: int, shift_id: int | None, typ: str, ts: str, note: str = '') -> None:
    get_db().execute("INSERT INTO events(user_id,shift_id,event_type,event_time,note,source_ip,created_at) VALUES(?,?,?,?,?,?,?)", (uid, shift_id, typ, ts, note, request.remote_addr or '', now_iso()))

@app.route('/', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        uid = request.form.get('user_id')
        pin = request.form.get('pin','')
        u = one('SELECT * FROM users WHERE id=? AND active=1', (uid,))
        if not u or not check_password_hash(u['pin_hash'], pin):
            flash('Incorrect account or PIN.', 'warn')
            return redirect(url_for('login'))
        session.clear(); session['user_id'] = u['id']; session['role'] = u['role']
        return redirect(url_for('admin_dashboard' if u['role']=='admin' else 'staff_dashboard'))
    users = active_staff() + all_rows("SELECT * FROM users WHERE role='admin' AND active=1 ORDER BY name")
    return render_template('login.html', clinic_name=CLINIC_NAME, users=users, port=PORT)

@app.route('/logout')
def logout():
    session.clear(); return redirect(url_for('login'))

@app.route('/staff')
@require_login
def staff_dashboard():
    u = current_user()
    if u['role'] == 'admin': return redirect(url_for('admin_dashboard'))
    o = open_shift(u['id'])
    raw = all_rows("SELECT * FROM shifts WHERE user_id=? AND status!='void' ORDER BY check_in_at DESC LIMIT 120", (u['id'],))
    shifts = [shift_out(x, x['status']=='open') for x in raw]
    unpaid = [s for s in shifts if s['check_out_at'] and not s['paid_cycle_id']]
    events = all_rows('SELECT * FROM events WHERE user_id=? ORDER BY event_time DESC LIMIT 120', (u['id'],))
    return render_template('staff.html', clinic_name=CLINIC_NAME, user=u, open_shift=o, shifts=shifts, events=events,
                           live_hours=row_hours(o, True) if o else 0, live_gross=row_gross(o, True) if o else 0,
                           unpaid_hours=sum(s['hours'] for s in unpaid), unpaid_gross=sum(s['gross'] for s in unpaid))


@app.route('/save-wage', methods=['POST'])
@require_login
def save_current_wage():
    u = current_user()
    if u['role'] != 'staff':
        return redirect(url_for('admin_dashboard'))
    raw = request.form.get('hourly_rate', '').strip()
    try:
        rate = round(float(raw), 2)
    except Exception:
        flash('Enter a valid hourly wage.', 'warn')
        return redirect(url_for('staff_dashboard'))
    if rate < 0:
        flash('Hourly wage cannot be negative.', 'warn')
        return redirect(url_for('staff_dashboard'))

    db = get_db()
    ts = now_iso()
    db.execute('UPDATE users SET hourly_rate=? WHERE id=?', (rate, u['id']))
    current_open = open_shift(u['id'])
    if current_open and not current_open['paid_cycle_id']:
        db.execute('UPDATE shifts SET hourly_rate=?, updated_at=? WHERE id=?', (rate, ts, current_open['id']))
        add_event(u['id'], current_open['id'], 'WAGE_UPDATE', ts, 'MOA saved current hourly wage: ' + money(rate) + '/hr. Active shift live payment updated.')
        msg = 'Hourly wage saved. Active shift live payment updated to ' + money(rate) + '/hr.'
    else:
        add_event(u['id'], None, 'WAGE_UPDATE', ts, 'MOA saved current hourly wage: ' + money(rate) + '/hr.')
        msg = 'Hourly wage saved. Future check-ins will use ' + money(rate) + '/hr.'
    db.commit()
    flash(msg, 'good')
    return redirect(url_for('staff_dashboard'))

@app.route('/check-in', methods=['POST'])
@require_login
def check_in():
    u = current_user()
    if u['role'] != 'staff': return redirect(url_for('admin_dashboard'))
    if open_shift(u['id']):
        flash('You are already checked in.', 'warn'); return redirect(url_for('staff_dashboard'))
    note = request.form.get('note','').strip(); ts = now_iso(); db = get_db()
    cur = db.execute("INSERT INTO shifts(user_id,check_in_at,hourly_rate,staff_note,status,created_at,updated_at) VALUES(?,?,?,?, 'open', ?, ?)", (u['id'], ts, float(u['hourly_rate'] or 0), note, ts, ts))
    sid = cur.lastrowid; add_event(u['id'], sid, 'CHECK_IN', ts, note); db.commit()
    flash('Check-in saved immediately.', 'good'); return redirect(url_for('staff_dashboard'))

@app.route('/check-out', methods=['POST'])
@require_login
def check_out():
    u = current_user()
    if u['role'] != 'staff': return redirect(url_for('admin_dashboard'))
    s = open_shift(u['id'])
    if not s:
        flash('You are not currently checked in.', 'warn'); return redirect(url_for('staff_dashboard'))
    note = request.form.get('note','').strip(); ts = now_iso(); db = get_db()
    combined = ' | '.join(x for x in [s['staff_note'], note] if x)
    db.execute("UPDATE shifts SET check_out_at=?, staff_note=?, status='completed', updated_at=? WHERE id=?", (ts, combined, ts, s['id']))
    add_event(u['id'], s['id'], 'CHECK_OUT', ts, note); db.commit()
    final = one('SELECT * FROM shifts WHERE id=?', (s['id'],))
    flash('Congratulations. Shift completed: {:.2f} hours, gross wage {}.'.format(row_hours(final), money(row_gross(final))), 'good')
    return redirect(url_for('staff_dashboard'))

@app.route('/staff-note', methods=['POST'])
@require_login
def staff_note():
    u = current_user(); s = open_shift(u['id']); note = request.form.get('note','').strip()
    if not s or not note:
        flash('No active shift or no note entered.', 'warn'); return redirect(url_for('staff_dashboard'))
    combined = ' | '.join(x for x in [s['staff_note'], note] if x); ts = now_iso(); db = get_db()
    db.execute('UPDATE shifts SET staff_note=?, updated_at=? WHERE id=?', (combined, ts, s['id']))
    add_event(u['id'], s['id'], 'STAFF_NOTE', ts, note); db.commit()
    flash('Note saved immediately for admin review.', 'good'); return redirect(url_for('staff_dashboard'))

def correction(sid: int, field: str, old: Any, new: Any, reason: str) -> None:
    if str(old or '') == str(new or ''): return
    admin = current_user()
    get_db().execute('INSERT INTO corrections(shift_id,admin_user_id,field_name,old_value,new_value,reason,created_at) VALUES(?,?,?,?,?,?,?)', (sid, admin['id'], field, str(old or ''), str(new or ''), reason, now_iso()))

@app.route('/admin')
@require_admin
def admin_dashboard():
    staff = active_staff()
    raw = all_rows("SELECT s.*, u.name staff_name FROM shifts s JOIN users u ON u.id=s.user_id ORDER BY s.check_in_at DESC LIMIT 400")
    shifts = [shift_out(x, x['status']=='open') for x in raw]
    events = all_rows("SELECT e.*, u.name staff_name FROM events e JOIN users u ON u.id=e.user_id ORDER BY e.event_time DESC LIMIT 350")
    cycles = all_rows('SELECT * FROM payment_cycles ORDER BY paid_at DESC LIMIT 40')
    corrections = all_rows("SELECT c.*, u.name admin_name FROM corrections c LEFT JOIN users u ON u.id=c.admin_user_id ORDER BY c.created_at DESC LIMIT 200")
    summary=[]
    for person in staff:
        rows = [shift_out(x, x['status']=='open') for x in all_rows("SELECT * FROM shifts WHERE user_id=? AND status!='void'", (person['id'],))]
        done = [x for x in rows if x['check_out_at']]
        unpaid = [x for x in done if not x['paid_cycle_id']]
        summary.append(dict(id=person['id'], name=person['name'], rate=person['hourly_rate'], open=sum(1 for x in rows if x['status']=='open'), notes=sum(1 for x in rows if x['staff_note']), unpaid_hours=sum(x['hours'] for x in unpaid), unpaid_gross=sum(x['gross'] for x in unpaid), all_hours=sum(x['hours'] for x in done), all_gross=sum(x['gross'] for x in done)))
    return render_template('admin.html', clinic_name=CLINIC_NAME, staff=staff, summary=summary, shifts=shifts, events=events, cycles=cycles, corrections=corrections)

@app.route('/admin/rate/<int:uid>', methods=['POST'])
@require_admin
def update_rate(uid: int):
    u = one("SELECT * FROM users WHERE id=? AND role='staff'", (uid,))
    if not u:
        flash('Staff not found.', 'warn'); return redirect(url_for('admin_dashboard'))
    try:
        rate = round(float(request.form.get('hourly_rate','0') or 0), 2)
    except Exception:
        flash('Enter a valid hourly wage.', 'warn'); return redirect(url_for('admin_dashboard'))
    if rate < 0:
        flash('Hourly wage cannot be negative.', 'warn'); return redirect(url_for('admin_dashboard'))
    db = get_db(); ts = now_iso()
    db.execute('UPDATE users SET hourly_rate=? WHERE id=?', (rate, uid))
    current_open = open_shift(uid)
    if current_open and not current_open['paid_cycle_id']:
        db.execute('UPDATE shifts SET hourly_rate=?, updated_at=? WHERE id=?', (rate, ts, current_open['id']))
        add_event(uid, current_open['id'], 'WAGE_UPDATE_ADMIN', ts, 'Admin saved hourly wage: ' + money(rate) + '/hr. Active shift live payment updated.')
        msg = u['name'] + ' hourly wage saved. Active shift live payment updated to ' + money(rate) + '/hr.'
    else:
        add_event(uid, None, 'WAGE_UPDATE_ADMIN', ts, 'Admin saved hourly wage: ' + money(rate) + '/hr.')
        msg = u['name'] + ' hourly wage saved. Future check-ins will use ' + money(rate) + '/hr.'
    db.commit()
    flash(msg, 'good')
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/shift/<int:sid>', methods=['POST'])
@require_admin
def update_shift(sid: int):
    s = one('SELECT * FROM shifts WHERE id=?', (sid,))
    if not s: flash('Shift not found.', 'warn'); return redirect(url_for('admin_dashboard'))
    if s['paid_cycle_id']:
        flash('Paid shifts are locked.', 'warn'); return redirect(url_for('admin_dashboard'))
    reason = request.form.get('reason','').strip() or 'Admin correction'
    ci = parse_dt(request.form.get('check_in_at'))
    co = parse_dt(request.form.get('check_out_at'))
    new_ci = ci.isoformat(timespec='seconds') if ci else s['check_in_at']
    new_co = co.isoformat(timespec='seconds') if co else None
    rate = float(request.form.get('hourly_rate','0') or 0)
    staff_note = request.form.get('staff_note','')
    admin_note = request.form.get('admin_note','')
    reviewed = 1 if request.form.get('reviewed') == 'on' else 0
    status = 'completed' if new_co else 'open'
    for f, old, new in [('check_in_at',s['check_in_at'],new_ci),('check_out_at',s['check_out_at'],new_co),('hourly_rate',s['hourly_rate'],rate),('staff_note',s['staff_note'],staff_note),('admin_note',s['admin_note'],admin_note),('reviewed',s['reviewed'],reviewed)]: correction(sid,f,old,new,reason)
    db=get_db(); db.execute("UPDATE shifts SET check_in_at=?, check_out_at=?, hourly_rate=?, staff_note=?, admin_note=?, reviewed=?, status=?, updated_at=? WHERE id=?", (new_ci,new_co,rate,staff_note,admin_note,reviewed,status,now_iso(),sid)); db.commit()
    flash('Shift saved. Correction audit record added.', 'good'); return redirect(url_for('admin_dashboard'))

@app.route('/admin/void/<int:sid>', methods=['POST'])
@require_admin
def void_shift(sid: int):
    s = one('SELECT * FROM shifts WHERE id=?', (sid,))
    if not s: flash('Shift not found.', 'warn'); return redirect(url_for('admin_dashboard'))
    if s['paid_cycle_id']:
        flash('Paid shifts are locked.', 'warn'); return redirect(url_for('admin_dashboard'))
    reason = request.form.get('reason','').strip() or 'Admin voided shift'
    correction(sid, 'status', s['status'], 'void', reason)
    get_db().execute("UPDATE shifts SET status='void', reviewed=1, admin_note=?, updated_at=? WHERE id=?", (reason, now_iso(), sid)); get_db().commit()
    flash('Shift voided. Events remain recorded.', 'good'); return redirect(url_for('admin_dashboard'))

@app.route('/admin/mark-paid', methods=['POST'])
@require_admin
def mark_paid():
    end_raw = request.form.get('period_end','').strip()
    end_dt = parse_dt(end_raw + 'T23:59:59') if len(end_raw)==10 else parse_dt(end_raw)
    if not end_dt:
        flash('Enter a valid payroll end date.', 'warn'); return redirect(url_for('admin_dashboard'))
    rows = all_rows("SELECT * FROM shifts WHERE status='completed' AND paid_cycle_id IS NULL AND check_out_at <= ? ORDER BY check_out_at", (end_dt.isoformat(timespec='seconds'),))
    if not rows:
        flash('No completed unpaid shifts up to that date.', 'warn'); return redirect(url_for('admin_dashboard'))
    total_h = sum(row_hours(x) for x in rows); total_g = sum(row_gross(x) for x in rows); admin = current_user(); db = get_db()
    cur = db.execute('INSERT INTO payment_cycles(period_end,paid_at,paid_by_user_id,note,total_hours,total_gross) VALUES(?,?,?,?,?,?)', (end_dt.isoformat(timespec='seconds'), now_iso(), admin['id'], request.form.get('note','').strip(), total_h, total_g))
    cycle_id = cur.lastrowid
    for x in rows: db.execute('UPDATE shifts SET paid_cycle_id=?, reviewed=1, updated_at=? WHERE id=?', (cycle_id, now_iso(), x['id']))
    db.commit(); flash('Payroll closed: {:.2f} hours, gross {}. New cycle starts now.'.format(total_h, money(total_g)), 'good')
    return redirect(url_for('admin_dashboard'))

@app.route('/change-pin', methods=['POST'])
@require_login
def change_pin():
    u=current_user(); old=request.form.get('old_pin',''); new=request.form.get('new_pin',''); confirm=request.form.get('confirm_pin','')
    target = 'admin_dashboard' if u['role']=='admin' else 'staff_dashboard'
    if not check_password_hash(u['pin_hash'], old): flash('Current PIN is incorrect.', 'warn'); return redirect(url_for(target))
    if len(new) < 4 or not new.isdigit() or new != confirm: flash('New PIN must be numeric, at least 4 digits, and confirmed.', 'warn'); return redirect(url_for(target))
    get_db().execute('UPDATE users SET pin_hash=? WHERE id=?', (hash_pin(new), u['id'])); get_db().commit(); flash('PIN saved.', 'good'); return redirect(url_for(target))

@app.route('/admin/export.csv')
@require_admin
def export_csv():
    out=io.StringIO(); w=csv.writer(out)
    w.writerow(['Clinic', CLINIC_NAME]); w.writerow(['Exported At', now_iso()]); w.writerow([])
    w.writerow(['Section','Staff','Status','Check In','Check Out','Hours','Hourly Wage','Gross','MOA Note','Admin Note','Reviewed','Paid Cycle','Shift ID'])
    for s in all_rows("SELECT s.*, u.name staff_name FROM shifts s JOIN users u ON u.id=s.user_id ORDER BY s.check_in_at"):
        live=s['status']=='open'; w.writerow(['SHIFT',s['staff_name'],s['status'],s['check_in_at'],s['check_out_at'] or 'OPEN','{:.2f}'.format(row_hours(s,live)),'{:.2f}'.format(float(s['hourly_rate'] or 0)),'{:.2f}'.format(row_gross(s,live)),s['staff_note'],s['admin_note'],'YES' if s['reviewed'] else 'NO',s['paid_cycle_id'] or '',s['id']])
    w.writerow([]); w.writerow(['Section','Staff','Event','Event Time','Note','Shift ID'])
    for e in all_rows("SELECT e.*, u.name staff_name FROM events e JOIN users u ON u.id=e.user_id ORDER BY e.event_time"):
        w.writerow(['EVENT',e['staff_name'],e['event_type'],e['event_time'],e['note'],e['shift_id'] or ''])
    w.writerow([]); w.writerow(['Section','Paid At','Period End','Hours','Gross','Note','Cycle ID'])
    for c in all_rows('SELECT * FROM payment_cycles ORDER BY paid_at'):
        w.writerow(['PAYMENT_CYCLE',c['paid_at'],c['period_end'],'{:.2f}'.format(c['total_hours']),'{:.2f}'.format(c['total_gross']),c['note'],c['id']])
    return Response(out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename={CLINIC_SLUG}-payroll-{date.today().isoformat()}.csv'})

@app.route('/admin/backup')
@require_admin
def backup_db():
    get_db().commit(); BACKUP_DIR.mkdir(exist_ok=True); stamp=datetime.now().strftime('%Y%m%d-%H%M%S')
    dst=BACKUP_DIR / f'{CLINIC_SLUG}-backup-{stamp}.sqlite3'; shutil.copy2(DB_PATH, dst)
    return send_file(dst, as_attachment=True, download_name=dst.name)

if __name__ == '__main__':
    DATA_DIR.mkdir(exist_ok=True); BACKUP_DIR.mkdir(exist_ok=True)
    with app.app_context(): init_db()
    app.run(host="0.0.0.0", port=5055, debug=False)
