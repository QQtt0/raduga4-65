import csv
import io
import os
import random
import secrets
import subprocess
import time
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, send_from_directory,
                   session, url_for)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config['SECRET_KEY'] = 'raduga-uchebnyj-klyuch'          
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'postgresql://localhost/raduga')
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(minutes=30)   
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'                        
db = SQLAlchemy(app)
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')  
ROLES = {'admin': 'Администратор', 'teacher': 'Учитель', 'student': 'Ученик', 'parent': 'Родитель'}
STATUS = {'present': 'Был', 'absent': 'Не был', 'late': 'Опоздал'}
DAYS = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница']

class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    login = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    full_name = db.Column(db.String(120), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    class_name = db.Column(db.String(10))                      
    parent_id = db.Column(db.Integer, db.ForeignKey('users.id'))  
    is_active = db.Column(db.Boolean, default=True)

    @property
    def short(self):                 
        p = self.full_name.split()
        return p[0] + ''.join(f' {x[0]}.' for x in p[1:3])

    @property
    def initials(self):
        p = self.full_name.split()
        return (p[0][0] + (p[1][0] if len(p) > 1 else '')).upper()


class Lesson(db.Model):
    __tablename__ = 'lessons'
    id = db.Column(db.Integer, primary_key=True)
    class_name = db.Column(db.String(10), nullable=False)
    weekday = db.Column(db.Integer, nullable=False)            
    number = db.Column(db.Integer, nullable=False)             
    subject = db.Column(db.String(60), nullable=False)
    room = db.Column(db.String(10))
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    teacher = db.relationship('User')


class Grade(db.Model):
    __tablename__ = 'grades'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    subject = db.Column(db.String(60), nullable=False)
    value = db.Column(db.Integer, nullable=False)              
    comment = db.Column(db.String(200))
    date = db.Column(db.Date, default=date.today)


class Attendance(db.Model):
    __tablename__ = 'attendance'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(10), nullable=False)         


class Homework(db.Model):
    __tablename__ = 'homework'
    id = db.Column(db.Integer, primary_key=True)
    class_name = db.Column(db.String(10), nullable=False)
    subject = db.Column(db.String(60), nullable=False)
    text = db.Column(db.String(1000), nullable=False)
    due = db.Column(db.Date, nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    teacher = db.relationship('User')


class News(db.Model):
    __tablename__ = 'news'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(150), nullable=False)
    text = db.Column(db.String(1000), nullable=False)
    created = db.Column(db.Date, default=date.today)
    author_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    author = db.relationship('User')


app.jinja_env.filters['ru'] = lambda d: d.strftime('%d.%m.%Y') if d else ''
app.jinja_env.filters['dm'] = lambda d: d.strftime('%d.%m') if d else ''
app.jinja_env.filters['f2'] = lambda v: f'{v:.2f}'.replace('.', ',') if v is not None else '—'


@app.before_request
def load_user():
    g.t0 = time.perf_counter()
    g.user = db.session.get(User, session['uid']) if 'uid' in session else None
    if request.method == 'POST':                      
        token = session.get('csrf')
        if not token or request.form.get('csrf') != token:
            abort(400)


def csrf_token():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_hex(16)
    return session['csrf']


app.jinja_env.globals['csrf_token'] = csrf_token


@app.after_request
def add_timing(resp):
    ms = round((time.perf_counter() - g.get('t0', time.perf_counter())) * 1000)
    resp.headers['X-Response-Time'] = f'{ms}ms'
    if ms > 2000:
        app.logger.warning('Медленный ответ: %s мс, адрес %s', ms, request.path)
    return resp


@app.context_processor
def common():                       
    return dict(user=g.user, ROLES=ROLES, STATUS=STATUS, DAYS=DAYS, today=date.today(),
                elapsed_ms=lambda: round((time.perf_counter() - g.get('t0', time.perf_counter())) * 1000))


def need(*roles):
    def deco(f):
        @wraps(f)
        def wrapper(*a, **k):
            if not g.user:
                return redirect(url_for('login'))
            if roles and g.user.role not in roles:
                abort(403)
            return f(*a, **k)
        return wrapper
    return deco


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
def error(e):
    return render_template('error.html', code=e.code), e.code


def average(grades):
    return round(sum(x.value for x in grades) / len(grades), 2) if grades else None


def get_date(text, default=None):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return default


def my_kids():
    if g.user.role == 'student':
        return [g.user]
    return User.query.filter_by(role='student', parent_id=g.user.id).all()


def pick_kid(kids):
    kid_id = request.args.get('kid', type=int)
    return next((k for k in kids if k.id == kid_id), kids[0] if kids else None)


def teacher_pairs():
    rows = db.session.query(Lesson.class_name, Lesson.subject).filter_by(teacher_id=g.user.id) \
        .distinct().order_by(Lesson.class_name, Lesson.subject).all()
    return [f'{c}|{s}' for c, s in rows]


def pick_pair():
    pairs = teacher_pairs()
    raw = request.values.get('pair')
    return pairs, (raw if raw in pairs else (pairs[0] if pairs else None))



@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        u = User.query.filter_by(login=request.form.get('login', '').strip()).first()
        if u and u.is_active and check_password_hash(u.password_hash, request.form.get('password', '')):
            session.clear()
            session.permanent = True
            session['uid'] = u.id
            return redirect(url_for('home'))
        flash('Неверный логин или пароль', 'err')
    return render_template('login.html')


@app.post('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/password', methods=['GET', 'POST'])
@need()
def password():
    if request.method == 'POST':
        old, new, again = request.form.get('old', ''), request.form.get('new', ''), request.form.get('again', '')
        if not check_password_hash(g.user.password_hash, old):
            flash('Текущий пароль указан неверно', 'err')
        elif len(new) < 6:
            flash('Новый пароль должен быть не короче 6 символов', 'err')
        elif new != again:
            flash('Новый пароль и подтверждение не совпадают', 'err')
        else:
            g.user.password_hash = generate_password_hash(new, method='pbkdf2:sha256')
            db.session.commit()
            flash('Пароль изменён', 'ok')
            return redirect(url_for('home'))
    return render_template('password.html')


@app.route('/')
@need()
def home():
    ctx = dict(news=News.query.order_by(News.id.desc()).limit(3).all())
    wd = date.today().weekday()
    if g.user.role in ('student', 'parent'):
        kids = my_kids()
        kid = pick_kid(kids)
        ctx.update(kids=kids, kid=kid)
        if kid:
            all_grades = Grade.query.filter_by(student_id=kid.id).all()
            ctx.update(
                lessons=Lesson.query.filter_by(class_name=kid.class_name, weekday=wd).order_by(Lesson.number).all(),
                last=Grade.query.filter_by(student_id=kid.id).order_by(Grade.date.desc(), Grade.id.desc()).limit(5).all(),
                avg=average(all_grades),
                homework=Homework.query.filter(Homework.class_name == kid.class_name, Homework.due >= date.today())
                .order_by(Homework.due).limit(4).all(),
                missed=Attendance.query.filter_by(student_id=kid.id, status='absent').count())
    elif g.user.role == 'teacher':
        ctx['lessons'] = Lesson.query.filter_by(teacher_id=g.user.id, weekday=wd).order_by(Lesson.number).all()
    else:
        ctx['counts'] = [('Учеников', User.query.filter_by(role='student').count()),
                         ('Учителей', User.query.filter_by(role='teacher').count()),
                         ('Уроков в неделю', Lesson.query.count()),
                         ('Оценок', Grade.query.count())]
    return render_template('home.html', **ctx)



@app.route('/schedule')
@need()
def schedule():
    if g.user.role in ('student', 'parent'):
        kid = pick_kid(my_kids())
        cls = kid.class_name if kid else None
    else:
        classes = [c for (c,) in db.session.query(Lesson.class_name).distinct().order_by(Lesson.class_name)]
        cls = request.args.get('c') or (classes[0] if classes else None)
    lessons = Lesson.query.filter_by(class_name=cls).order_by(Lesson.weekday, Lesson.number).all() if cls else []
    days = [[l for l in lessons if l.weekday == d] for d in range(5)]
    extra = {}
    if g.user.role in ('teacher', 'admin'):
        extra['classes'] = [c for (c,) in db.session.query(Lesson.class_name).distinct().order_by(Lesson.class_name)]
    if g.user.role == 'admin':
        extra['teachers'] = User.query.filter_by(role='teacher').order_by(User.full_name).all()
    return render_template('schedule.html', cls=cls, days=days, kids=my_kids() if g.user.role in ('student', 'parent') else [],
                           kid=pick_kid(my_kids()) if g.user.role in ('student', 'parent') else None, **extra)


@app.post('/schedule/add')
@need('admin')
def schedule_add():
    f = request.form
    cls, subject = f.get('class_name', '').strip(), f.get('subject', '').strip()
    wd, num, tid = f.get('weekday', type=int), f.get('number', type=int), f.get('teacher_id', type=int)
    teacher = db.session.get(User, tid) if tid else None
    if not cls or not subject or wd is None or not num or not teacher or teacher.role != 'teacher':
        flash('Заполните класс, предмет, день, номер урока и учителя', 'err')
    elif not 0 <= wd <= 4 or not 1 <= num <= 8:
        flash('Неверный день недели или номер урока', 'err')
    elif Lesson.query.filter_by(class_name=cls, weekday=wd, number=num).first():
        flash(f'У класса {cls} в это время уже есть урок', 'err')         
    elif Lesson.query.filter_by(teacher_id=tid, weekday=wd, number=num).first():
        flash('Этот учитель в это время ведёт урок в другом классе', 'err') 
    else:
        db.session.add(Lesson(class_name=cls, weekday=wd, number=num, subject=subject, room=f.get('room', '')[:10], teacher_id=tid))
        db.session.commit()
        flash('Урок добавлен', 'ok')
    return redirect(url_for('schedule', c=cls))


@app.post('/schedule/<int:lid>/delete')
@need('admin')
def schedule_delete(lid):
    lesson = db.session.get(Lesson, lid) or abort(404)
    cls = lesson.class_name
    db.session.delete(lesson)
    db.session.commit()
    return redirect(url_for('schedule', c=cls))


@app.route('/grades')
@need('teacher', 'student', 'parent')
def grades():
    if g.user.role == 'teacher':                      
        pairs, cur = pick_pair()
        q = request.args.get('q', '').strip().lower()
        rows = []
        if cur:
            cls, subject = cur.split('|')
            for st in User.query.filter_by(role='student', class_name=cls).order_by(User.full_name).all():
                if q and q not in st.full_name.lower():     # поиск по ФИО
                    continue
                gs = Grade.query.filter_by(student_id=st.id, subject=subject).order_by(Grade.date).all()
                rows.append(dict(st=st, grades=gs, avg=average(gs)))
        return render_template('grades.html', pairs=pairs, cur=cur, rows=rows, q=request.args.get('q', ''))
    kids = my_kids()                                 
    kid = pick_kid(kids)
    subjects, total = [], None
    if kid:
        by = {}
        everything = Grade.query.filter_by(student_id=kid.id).order_by(Grade.date).all()
        for x in everything:
            by.setdefault(x.subject, []).append(x)
        subjects = [dict(name=n, grades=l, avg=average(l)) for n, l in sorted(by.items())]
        total = average(everything)
    return render_template('grades.html', kids=kids, kid=kid, subjects=subjects, total=total)


@app.post('/grades/add')
@need('teacher')
def grade_add():
    f = request.form
    pair = f.get('pair')
    student = db.session.get(User, f.get('student', type=int) or 0)
    if pair not in teacher_pairs() or not student:
        abort(403)
    cls, subject = pair.split('|')
    value = f.get('value', type=int)
    day = get_date(f.get('date'), date.today())                 
    if student.class_name != cls or not value or not 1 <= value <= 5:
        flash('Выберите ученика и оценку от 1 до 5', 'err')
    elif day > date.today():
        flash('Дата оценки не может быть в будущем', 'err')
    else:
        db.session.add(Grade(student_id=student.id, teacher_id=g.user.id, subject=subject, value=value, date=day,
                             comment=f.get('comment', '')[:200] or None))
        db.session.commit()
        flash(f'Оценка {value} выставлена: {student.short}', 'ok')
    return redirect(url_for('grades', pair=pair))


@app.post('/grades/<int:gid>/delete')
@need('teacher')
def grade_delete(gid):
    grade = db.session.get(Grade, gid) or abort(404)
    if grade.teacher_id != g.user.id:
        abort(403)
    student = db.session.get(User, grade.student_id)
    db.session.delete(grade)
    db.session.commit()
    flash('Оценка удалена', 'ok')
    return redirect(url_for('grades', pair=f'{student.class_name}|{grade.subject}'))


@app.route('/homework')
@need('teacher', 'student', 'parent')
def homework():
    if g.user.role == 'teacher':
        items = Homework.query.filter_by(teacher_id=g.user.id).order_by(Homework.due.desc()).limit(40).all()
        return render_template('homework.html', items=items, pairs=teacher_pairs())
    kids = my_kids()
    kid = pick_kid(kids)
    items = Homework.query.filter_by(class_name=kid.class_name).order_by(Homework.due.desc()).limit(40).all() if kid else []
    return render_template('homework.html', items=items, kids=kids, kid=kid)


@app.post('/homework/add')
@need('teacher')
def homework_add():
    pair, text, due = request.form.get('pair'), request.form.get('text', '').strip(), get_date(request.form.get('due'))
    if pair not in teacher_pairs():
        abort(403)
    if not text or not due:
        flash('Заполните задание и срок сдачи', 'err')
    else:
        cls, subject = pair.split('|')
        db.session.add(Homework(class_name=cls, subject=subject, text=text[:1000], due=due, teacher_id=g.user.id))
        db.session.commit()
        flash('Задание добавлено', 'ok')
    return redirect(url_for('homework'))


@app.post('/homework/<int:hid>/delete')
@need('teacher')
def homework_delete(hid):
    hw = db.session.get(Homework, hid) or abort(404)
    if hw.teacher_id != g.user.id:
        abort(403)
    db.session.delete(hw)
    db.session.commit()
    return redirect(url_for('homework'))


@app.route('/attendance', methods=['GET', 'POST'])
@need('teacher', 'student', 'parent')
def attendance():
    if g.user.role == 'teacher':
        classes = sorted({p.split('|')[0] for p in teacher_pairs()})
        cls = request.values.get('c') if request.values.get('c') in classes else (classes[0] if classes else None)
        day = get_date(request.values.get('d'), date.today())
        studs = User.query.filter_by(role='student', class_name=cls).order_by(User.full_name).all() if cls else []
        if request.method == 'POST':
            for st in studs:
                status = request.form.get(f'st_{st.id}')
                if status not in STATUS:
                    continue
                rec = Attendance.query.filter_by(student_id=st.id, date=day).first()
                if rec:
                    rec.status = status
                else:
                    db.session.add(Attendance(student_id=st.id, date=day, status=status))
            db.session.commit()
            flash('Посещаемость сохранена', 'ok')
            return redirect(url_for('attendance', c=cls, d=day.isoformat()))
        marks = {a.student_id: a.status for a in Attendance.query.filter_by(date=day).all()}
        return render_template('attendance.html', classes=classes, cls=cls, day=day, studs=studs, marks=marks)
    kids = my_kids()
    kid = pick_kid(kids)
    records = Attendance.query.filter_by(student_id=kid.id).order_by(Attendance.date.desc()).limit(30).all() if kid else []
    return render_template('attendance.html', kids=kids, kid=kid, records=records)


@app.route('/news')
@need()
def news():
    q = request.args.get('q', '').strip()
    query = News.query
    if q:                                                   
        query = query.filter(db.or_(News.title.ilike(f'%{q}%'), News.text.ilike(f'%{q}%')))
    return render_template('news.html', items=query.order_by(News.id.desc()).limit(40).all(), q=q)


@app.post('/news/add')
@need('teacher', 'admin')
def news_add():
    title, text = request.form.get('title', '').strip(), request.form.get('text', '').strip()
    if title and text:
        db.session.add(News(title=title[:150], text=text[:1000], author_id=g.user.id))
        db.session.commit()
        flash('Объявление опубликовано', 'ok')
    else:
        flash('Заполните заголовок и текст', 'err')
    return redirect(url_for('news'))


@app.post('/news/<int:nid>/delete')
@need('teacher', 'admin')
def news_delete(nid):
    item = db.session.get(News, nid) or abort(404)
    if g.user.role != 'admin' and item.author_id != g.user.id:
        abort(403)
    db.session.delete(item)
    db.session.commit()
    return redirect(url_for('news'))


@app.route('/users')
@need('admin')
def users():
    q, role = request.args.get('q', '').strip(), request.args.get('role', '')
    query = User.query
    if q:                                                      
        query = query.filter(db.or_(User.full_name.ilike(f'%{q}%'), User.login.ilike(f'%{q}%')))
    if role in ROLES:
        query = query.filter_by(role=role)
    return render_template('users.html', users=query.order_by(User.role, User.full_name).all(), q=q, role=role,
                           parents=User.query.filter_by(role='parent').order_by(User.full_name).all())


@app.post('/users/<int:uid>/password')
@need('admin')
def user_password(uid):
    """Администратор задаёт новый пароль (например, если ученик забыл свой)."""
    u = db.session.get(User, uid) or abort(404)
    pw = request.form.get('password', '')
    if len(pw) < 6:
        flash('Пароль должен быть не короче 6 символов', 'err')
    else:
        u.password_hash = generate_password_hash(pw, method='pbkdf2:sha256')
        db.session.commit()
        flash(f'Пароль пользователя {u.short} изменён', 'ok')
    return redirect(url_for('users'))


@app.post('/users/add')
@need('admin')
def user_add():
    f = request.form
    login_, name, pw, role = f.get('login', '').strip(), f.get('full_name', '').strip(), f.get('password', ''), f.get('role')
    if not login_ or not name or len(pw) < 6 or role not in ROLES:
        flash('Заполните логин, ФИО, роль и пароль (от 6 символов)', 'err')
    elif User.query.filter_by(login=login_).first():
        flash('Такой логин уже есть', 'err')
    else:
        db.session.add(User(login=login_, full_name=name, role=role, password_hash=generate_password_hash(pw, method='pbkdf2:sha256'),
                            class_name=f.get('class_name', '').strip() or None if role == 'student' else None,
                            parent_id=f.get('parent_id', type=int) if role == 'student' else None))
        db.session.commit()
        flash('Пользователь создан', 'ok')
    return redirect(url_for('users'))


@app.post('/users/<int:uid>/toggle')
@need('admin')
def user_toggle(uid):
    u = db.session.get(User, uid) or abort(404)
    if u.id != g.user.id:
        u.is_active = not u.is_active
        db.session.commit()
    return redirect(url_for('users'))


@app.post('/users/<int:uid>/delete')
@need('admin')
def user_delete(uid):
    """Удаление пользователя. Сначала убираем связанные записи, потом самого человека."""
    u = db.session.get(User, uid) or abort(404)
    if u.id == g.user.id:
        flash('Нельзя удалить самого себя', 'err')
        return redirect(url_for('users'))
    if u.role == 'teacher' and Grade.query.filter_by(teacher_id=u.id).first():
        flash('У этого учителя есть выставленные оценки, удалить его нельзя. Лучше заблокируйте.', 'err')
        return redirect(url_for('users'))
    if u.role == 'student':                                  
        Grade.query.filter_by(student_id=u.id).delete()
        Attendance.query.filter_by(student_id=u.id).delete()
    elif u.role == 'parent':                                 
        User.query.filter_by(parent_id=u.id).update({'parent_id': None})
    elif u.role == 'teacher':                                
        Lesson.query.filter_by(teacher_id=u.id).delete()
        Homework.query.filter_by(teacher_id=u.id).delete()
    News.query.filter_by(author_id=u.id).delete()            
    name = u.short
    db.session.delete(u)
    db.session.commit()
    flash(f'Пользователь {name} удалён', 'ok')
    return redirect(url_for('users'))


#экспорт
def csv_response(filename, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(header)
    w.writerows(rows)
    data = ('\ufeff' + buf.getvalue()).encode('utf-8')          
    return Response(data, mimetype='text/csv; charset=utf-8', headers={'Content-Disposition': f'attachment; filename={filename}'})

@app.route('/export/grades')
@need()
def export_grades():
    if g.user.role == 'teacher':                                  
        pairs, cur = pick_pair()
        if not cur:
            abort(404)
        cls, subject = cur.split('|')
        rows = [(st.full_name, x.date.strftime('%d.%m.%Y'), x.value, x.comment or '')
                for st in User.query.filter_by(role='student', class_name=cls).order_by(User.full_name)
                for x in Grade.query.filter_by(student_id=st.id, subject=subject).order_by(Grade.date)]
        return csv_response('grades.csv', ['Ученик', 'Дата', 'Оценка', 'Комментарий'], rows)
    if g.user.role == 'admin':                                   
        studs = {u.id: u for u in User.query.filter_by(role='student')}
        teachers = {u.id: u.short for u in User.query.filter_by(role='teacher')}
        rows = [(studs[x.student_id].class_name, studs[x.student_id].full_name, x.subject, x.date.strftime('%d.%m.%Y'),
                 x.value, teachers.get(x.teacher_id, '')) for x in Grade.query.order_by(Grade.date) if x.student_id in studs]
        return csv_response('grades_all.csv', ['Класс', 'Ученик', 'Предмет', 'Дата', 'Оценка', 'Учитель'], rows)
    kid = pick_kid(my_kids())                                      
    if not kid:
        abort(404)
    rows = [(x.subject, x.date.strftime('%d.%m.%Y'), x.value, x.comment or '')
            for x in Grade.query.filter_by(student_id=kid.id).order_by(Grade.subject, Grade.date)]
    return csv_response('grades.csv', ['Предмет', 'Дата', 'Оценка', 'Комментарий'], rows)


@app.route('/export/attendance')
@need()
def export_attendance():
    if g.user.role in ('teacher', 'admin'):
        classes = sorted({p.split('|')[0] for p in teacher_pairs()}) if g.user.role == 'teacher' else \
            [c for (c,) in db.session.query(User.class_name).filter(User.class_name.isnot(None)).distinct()]
        cls = request.args.get('c') if request.args.get('c') in classes else (classes[0] if classes else None)
        studs = User.query.filter_by(role='student', class_name=cls).order_by(User.full_name).all() if cls else []
    else:
        studs = [k for k in [pick_kid(my_kids())] if k]
    rows = [(st.class_name, st.full_name, a.date.strftime('%d.%m.%Y'), STATUS[a.status])
            for st in studs for a in Attendance.query.filter_by(student_id=st.id).order_by(Attendance.date)]
    return csv_response('attendance.csv', ['Класс', 'Ученик', 'Дата', 'Статус'], rows)


# копии бд (адм)
@app.route('/backup')
@need('admin')
def backup():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    names = sorted((n for n in os.listdir(BACKUP_DIR) if n.startswith('raduga_') and n.endswith('.sql')), reverse=True)
    items = [(n, round(os.path.getsize(os.path.join(BACKUP_DIR, n)) / 1024)) for n in names]
    return render_template('backup.html', items=items)


@app.post('/backup/create')
@need('admin')
def backup_create():
    """Создаёт копию базы утилитой pg_dump (она ставится вместе с PostgreSQL)."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    name = datetime.now().strftime('raduga_%Y%m%d_%H%M%S.sql')
    path = os.path.join(BACKUP_DIR, name)
    try:
        r = subprocess.run(['pg_dump', '--dbname', app.config['SQLALCHEMY_DATABASE_URI'], '--file', path],
                           capture_output=True, text=True, timeout=120)
        ok, err = r.returncode == 0, r.stderr.strip()[:200]
    except (OSError, subprocess.SubprocessError) as e:
        ok, err = False, str(e)[:200]
    if ok:
        flash(f'Резервная копия создана: {name}', 'ok')
    else:
        if os.path.exists(path):
            os.remove(path)
        flash(f'Не удалось создать копию: {err}', 'err')
    return redirect(url_for('backup'))


@app.route('/backup/<name>')
@need('admin')
def backup_download(name):
    if not (name.startswith('raduga_') and name.endswith('.sql')):
        abort(404)
    return send_from_directory(BACKUP_DIR, name, as_attachment=True)


def make_demo():
    rnd = random.Random(3)

    def add(login, name, role, pw, cls=None, parent=None):
        u = User(login=login, full_name=name, role=role, class_name=cls, parent_id=parent.id if parent else None,
                 password_hash=generate_password_hash(pw, method='pbkdf2:sha256'))
        db.session.add(u)
        db.session.flush()                       
        return u

    admin = add('admin', 'Администратор школы', 'admin', 'admin123')
    t1 = add('teacher', 'Иванова Анна Петровна', 'teacher', 'teacher123')
    t2 = add('teacher2', 'Смирнов Игорь Олегович', 'teacher', 'teacher123')
    t3 = add('teacher3', 'Кузнецова Елена Викторовна', 'teacher', 'teacher123')
    parent = add('parent', 'Петрова Ольга Ивановна', 'parent', 'parent123')
    names = ['Петров Пётр Сергеевич', 'Соколова Мария Андреевна', 'Лебедев Артём Игоревич',
             'Новикова София Павловна', 'Морозов Кирилл Денисович', 'Волкова Дарья Алексеевна']
    students = [add('student' if i == 0 else f'student{i + 1}', n, 'student', 'student123', '9А', parent if i == 0 else None)
                for i, n in enumerate(names)]

    plan = [[('Математика', t1), ('Русский язык', t2), ('История', t3), ('Физика', t1)],
            [('Литература', t2), ('Математика', t1), ('Информатика', t3), ('История', t3)],
            [('Русский язык', t2), ('Физика', t1), ('Математика', t1), ('Литература', t2)],
            [('Информатика', t3), ('Математика', t1), ('Русский язык', t2), ('История', t3)],
            [('Литература', t2), ('Физика', t1), ('Информатика', t3), ('Математика', t1)]]
    for wd, day in enumerate(plan):
        for num, (subject, teacher) in enumerate(day, 1):
            db.session.add(Lesson(class_name='9А', weekday=wd, number=num, subject=subject, teacher_id=teacher.id,
                                  room=str(100 + wd * 4 + num)))
    subjects = {'Математика': t1, 'Физика': t1, 'Русский язык': t2, 'Литература': t2, 'История': t3, 'Информатика': t3}
    for st in students:
        for subject, teacher in subjects.items():
            for _ in range(rnd.randint(4, 7)):
                db.session.add(Grade(student_id=st.id, teacher_id=teacher.id, subject=subject,
                                     value=rnd.choice([3, 4, 4, 5, 5, 5, 2]),
                                     date=date.today() - timedelta(days=rnd.randint(0, 50))))
        for _ in range(rnd.randint(1, 4)):
            db.session.add(Attendance(student_id=st.id, date=date.today() - timedelta(days=rnd.randint(1, 40)),
                                      status=rnd.choice(['absent', 'late', 'absent'])))
    texts = {'Математика': 'Решить задачи №15–20 из учебника.', 'Русский язык': 'Упражнение 87, выписать орфограммы.',
             'История': 'Прочитать параграф 12, ответить на вопросы.', 'Информатика': 'Сделать таблицу в Excel по образцу.'}
    for i, (subject, text) in enumerate(texts.items()):
        db.session.add(Homework(class_name='9А', subject=subject, text=text, due=date.today() + timedelta(days=i + 1),
                                teacher_id=subjects[subject].id))
    db.session.add(News(title='Добро пожаловать в «Радугу»!', author_id=admin.id,
                        text='Здесь можно смотреть расписание, оценки, домашние задания и объявления.'))
    db.session.add(News(title='Родительское собрание', author_id=t1.id, text='В четверг в 18:00 в кабинете 101.'))
    db.session.commit()


with app.app_context():
    db.create_all()                   
    if not User.query.first():
        make_demo()

if __name__ == '__main__':
    app.run(debug=True, port=5001)    