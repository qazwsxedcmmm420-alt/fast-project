import os
import csv
import io
import base64
from datetime import datetime, timedelta
import requests
from flask import Flask, render_template, request, redirect, url_for, session, send_from_directory, flash, Response
from flask_sqlalchemy import SQLAlchemy
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "super_secret_key_123")
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)

# رابط الاتصال بقاعدة بيانات MySQL
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get("DATABASE_URL", "mysql+pymysql://root:password@localhost/deposit_app")
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)

UPLOAD_FOLDER = "static/uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# دالة لتحديد التوقيت المحلي (توقيت العراق UTC+3)
def get_local_time():
    return datetime.utcnow() + timedelta(hours=3)

# ----------------- نماذج قاعدة البيانات (MySQL Models) -----------------

class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.String(50), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    password = db.Column(db.String(200), nullable=False, default='')  # كلمة المرور المشفرة
    role = db.Column(db.String(20), nullable=False, default='user')    # 'admin' (مدير), 'staff' (مسؤول), 'user' (مستخدم)
    profile_image = db.Column(db.Text, default='')
    # ترتيب العمليات تنازلياً (الأحدث أولاً) تلقائياً
    transactions = db.relationship('Transaction', backref='user', lazy=True, cascade="all, delete-orphan", order_by="Transaction.date.desc()")
    agents = db.relationship('Agent', backref='user', lazy=True, cascade="all, delete-orphan")

class Transaction(db.Model):
    __tablename__ = 'transactions'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    agent_name = db.Column(db.String(100), nullable=False)
    trans_type = db.Column(db.String(50), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    date = db.Column(db.DateTime, default=get_local_time)

# نموذج رأس المال الجديد
class Capital(db.Model):
    __tablename__ = 'capital'
    id = db.Column(db.Integer, primary_key=True)
    amount = db.Column(db.Float, nullable=False)
    note = db.Column(db.String(255), default='رأس المال الأساسي')
    date = db.Column(db.DateTime, default=get_local_time)

# نموذج مستقل لأسماء مسجلي العمليات مخصص لكل مستخدم على حدة
class Agent(db.Model):
    __tablename__ = 'agents'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    date = db.Column(db.DateTime, default=get_local_time)

# إنشاء الجداول تلقائياً وإنشاء مدير افتراضي عند عدم وجوده
with app.app_context():
    db.create_all()

    # إضافة الأعمدة تلقائياً إذا كانت مفقودة في قاعدة البيانات القديمة
    try:
        db.session.execute(db.text("ALTER TABLE users ADD COLUMN password VARCHAR(200) NOT NULL DEFAULT '';"))
        db.session.commit()
    except Exception:
        db.session.rollback()

    try:
        db.session.execute(db.text("ALTER TABLE users ADD COLUMN role VARCHAR(20) NOT NULL DEFAULT 'user';"))
        db.session.commit()
    except Exception:
        db.session.rollback()

    try:
        db.session.execute(db.text("ALTER TABLE users MODIFY COLUMN profile_image TEXT;"))
        db.session.commit()
    except Exception:
        db.session.rollback()

    try:
        db.session.execute(db.text("ALTER TABLE agents ADD COLUMN user_id INT NULL;"))
        db.session.commit()
    except Exception:
        db.session.rollback()

    # التحقق من وجود مدير أساسي، وإذا لم يوجد يتم إنشاؤه تلقائياً
    admin_exists = User.query.filter_by(role='admin').first()
    if not admin_exists:
        default_admin = User(
            user_id="admin",
            name="المدير العام",
            password=generate_password_hash("admin123"),
            role="admin"
        )
        db.session.add(default_admin)
        db.session.commit()

# ----------------- المسارات والدوال -----------------

# --- مسار الصفحة الرئيسية Redirect ---
@app.route("/")
def home():
    return redirect(url_for("user_login"))

# --- 1. دخول المستخدم العادي (ID فقط) ---
@app.route("/login", methods=["GET", "POST"], endpoint="user_login")
def user_login():
    if request.method == "POST":
        user_id = request.form.get("user_id", "").strip()
        u = User.query.filter_by(user_id=user_id).first()

        if u and u.role == "user":
            session.permanent = True
            session["user_db_id"] = u.id
            session["user_id"] = u.user_id
            session["user_name"] = u.name
            session["role"] = u.role
            return redirect(url_for("my_account"))
        else:
            return render_template("login.html", error="معرف الحساب غير موجود أو غير مخصص للمستخدمين")

    return render_template("login.html")

# --- 2. دخول المسؤول والموظف (ID + Password) ---
@app.route("/admin/login", methods=["GET", "POST"], endpoint="admin_login")
def admin_login():
    if request.method == "POST":
        user_id = request.form.get("user_id", "").strip()
        password = request.form.get("password", "").strip()

        u = User.query.filter_by(user_id=user_id).first()

        if u and check_password_hash(u.password, password) and u.role in ["admin", "staff"]:
            session["user_db_id"] = u.id
            session["user_id"] = u.user_id
            session["user_name"] = u.name
            session["role"] = u.role

            if u.role == "admin":
                return redirect(url_for("admin"))
            else:
                return redirect(url_for("staff_dashboard"))
        else:
            return render_template("admin_login.html", error="معرف الحساب أو كلمة المرور غير صحيحة")

    return render_template("admin_login.html")

@app.route("/logout")
def logout():
    role = session.get("role")
    session.clear()
    if role in ["admin", "staff"]:
        return redirect(url_for("admin_login"))
    return redirect(url_for("user_login"))

# دالة مساعدة لجلب وعمل حسابات المستخدمين من MySQL
def get_processed_users():
    users = User.query.filter_by(role='user').all()
    users_list = []
    for u in users:
        balance = 0.0
        for t in u.transactions:
            if "سحب" in t.trans_type or "(-)" in t.trans_type:
                balance -= t.amount
            else:
                balance += t.amount

        users_list.append({
            "DB_ID": u.id,
            "User_ID": u.user_id,
            "Name": u.name,
            "Profile_Image": u.profile_image,
            "Balance": balance
        })
    return users_list

# ----------------- 3. لوحة تحكم المدير (Admin Dashboard) -----------------
@app.route("/admin")
def admin():
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    filter_type = request.args.get("filter", "all")
    all_users_list = get_processed_users()

    # تصفية المستخدمين بناءً على الفلتر المطلوب
    if filter_type == "debts":
        users_list = [u for u in all_users_list if u['Balance'] < 0]
    elif filter_type == "positive":
        users_list = [u for u in all_users_list if u['Balance'] > 0]
    else:
        users_list = all_users_list

    total_debts = sum(u['Balance'] for u in all_users_list if u['Balance'] < 0)
    total_positive_balances = sum(u['Balance'] for u in all_users_list if u['Balance'] > 0)

    net_balance = total_positive_balances + total_debts
    base_capital = db.session.query(db.func.sum(Capital.amount)).scalar() or 0.0
    total_capital = base_capital

    return render_template(
        "admin_dashboard.html",
        users=users_list,
        total_debts=total_debts,
        total_positive_balances=total_positive_balances,
        net_balance=net_balance,
        total_capital=total_capital,
        current_filter=filter_type
    )

@app.route("/admin/debts", endpoint="admin_debts")
def admin_debts():
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))
    return redirect(url_for("admin", filter="debts"))

# --- مسار النسخ الاحتياطي للبيانات (للمدير فقط) ---
@app.route("/admin/backup/csv")
def backup_database():
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output)

    users = User.query.filter_by(role='user').order_by(User.id.asc()).all()

    for u in users:
        writer.writerow([f"المستخدم: {u.name}", f"User ID: {u.user_id}"])
        writer.writerow(['Transaction ID', 'Agent Name', 'Transaction Type', 'Amount', 'Date'])

        user_transactions = (
            Transaction.query.filter_by(user_id=u.id)
            .order_by(Transaction.date.asc(), Transaction.id.asc())
            .all()
        )

        if user_transactions:
            for t in user_transactions:
                writer.writerow([t.id, t.agent_name, t.trans_type, t.amount, t.date])
        else:
            writer.writerow(['-', '-', 'لا توجد عمليات مسجلة', 0, '-'])

        # فاصل من صفين فارغين بين كل مستخدم والذي يليه
        writer.writerow([])
        writer.writerow([])

    writer.writerow(['--- سجل رأس المال ---'])
    writer.writerow(['Capital ID', 'Amount', 'Note', 'Date'])
    capitals = Capital.query.order_by(Capital.id.asc()).all()
    for c in capitals:
        writer.writerow([c.id, c.amount, c.note, c.date])

    output.seek(0)

    return Response(
        output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment;filename=financial_full_backup.csv"}
    )

@app.route("/admin/add_capital", methods=["POST"])
def add_capital():
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    amt_str = request.form.get("capital_amount", "0").replace(",", "").strip()
    note = request.form.get("capital_note", "رأس المال الأساسي").strip()

    try:
        amount = float(amt_str)
    except ValueError:
        amount = 0.0

    if amount != 0:
        new_capital = Capital(amount=amount, note=note)
        db.session.add(new_capital)
        db.session.commit()

    return redirect(url_for("admin_capital_log"))

@app.route("/admin/capital-log")
def admin_capital_log():
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    capital_transactions = Capital.query.order_by(Capital.date.desc()).all()

    formatted_transactions = []
    for c in capital_transactions:
        formatted_transactions.append({
            "ID": c.id,
            "Type": "تعديل رأس المال",
            "Note": c.note,
            "Amount": c.amount,
            "Date": c.date.strftime("%Y-%m-%d %H:%M:%S") if c.date else ""
        })

    return render_template("admin_capital_log.html", transactions=formatted_transactions)

@app.route("/admin/capital/edit/<int:id>", methods=["POST"])
def edit_capital(id):
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    capital_item = Capital.query.get_or_404(id)
    amt_str = request.form.get("capital_amount", "0").replace(",", "").strip()
    note = request.form.get("capital_note", "").strip()

    try:
        capital_item.amount = float(amt_str)
    except ValueError:
        pass

    if note:
        capital_item.note = note

    db.session.commit()
    return redirect(url_for("admin_capital_log"))

@app.route("/admin/capital/delete/<int:id>")
def delete_capital(id):
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    capital_item = Capital.query.get_or_404(id)
    db.session.delete(capital_item)
    db.session.commit()

    return redirect(url_for("admin_capital_log"))

@app.route("/admin/add_user", methods=["GET", "POST"])
def add_user():
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    if request.method == "POST":
        user_id = request.form.get("user_id", "").strip()
        name = request.form.get("name", "").strip()
        password = request.form.get("password", "").strip()
        role = request.form.get("role", "user")

        if User.query.filter_by(user_id=user_id).first():
            return render_template("add_user.html", error="رقم التعريف مستخدم مسبقاً.")

        if user_id and name:
            hashed_password = generate_password_hash(password) if password else ""
            new_user = User(
                user_id=user_id,
                name=name,
                password=hashed_password,
                role=role
            )
            db.session.add(new_user)
            db.session.commit()
            return redirect(url_for("admin"))
        else:
            return render_template("add_user.html", error="يرجى ملء الحقول الإجبارية (معرف الحساب والاسم).")

    return render_template("add_user.html")

@app.route("/admin/delete_user/<int:id>")
def delete_user(id):
    if session.get("role") != "admin":
        return redirect(url_for("admin_login"))

    u = User.query.get_or_404(id)
    if u.role != "admin":
        db.session.delete(u)
        db.session.commit()

    return redirect(url_for("admin"))

# ----------------- 4. لوحة تحكم المسؤول (Staff Dashboard) -----------------
@app.route("/staff")
def staff_dashboard():
    if session.get("role") not in ["admin", "staff"]:
        return redirect(url_for("admin_login"))

    filter_type = request.args.get("filter", "all")
    all_users_list = get_processed_users()

    if filter_type == "debts":
        users_list = [u for u in all_users_list if u['Balance'] < 0]
    elif filter_type == "positive":
        users_list = [u for u in all_users_list if u['Balance'] > 0]
    else:
        users_list = all_users_list

    total_debts = sum(u['Balance'] for u in all_users_list if u['Balance'] < 0)
    total_positive_balances = sum(u['Balance'] for u in all_users_list if u['Balance'] > 0)
    net_balance = total_positive_balances + total_debts

    return render_template(
        "staff_dashboard.html",
        users=users_list,
        total_debts=total_debts,
        total_positive_balances=total_positive_balances,
        net_balance=net_balance,
        current_filter=filter_type
    )

# ----------------- 5. إدارة أسماء مسجلي العمليات (Agents Management) -----------------
@app.route("/admin/agents", methods=["GET"])
def manage_agents():
    if session.get("role") not in ["admin", "staff"]:
        return redirect(url_for("admin_login"))

    user_id_param = request.args.get("user_id", "").strip()
    if user_id_param:
        target_user = User.query.filter_by(user_id=user_id_param).first()
        if target_user:
            agents = Agent.query.filter_by(user_id=target_user.id).order_by(Agent.date.desc()).all()
        else:
            agents = []
    else:
        agents = Agent.query.order_by(Agent.date.desc()).all()

    return render_template("manage_agents.html", agents=agents)

@app.route("/admin/agent/delete/<int:id>")
def delete_agent(id):
    if session.get("role") not in ["admin", "staff"]:
        return redirect(url_for("admin_login"))

    agent = Agent.query.get_or_404(id)
    db.session.delete(agent)
    db.session.commit()

    return redirect(url_for("manage_agents"))

# مسار حذف الاسم عن طريق AJAX مباشرة عند الضغط على زر X في القائمة المنسدلة
@app.route("/admin/agent/delete_by_name/<path:name>", methods=["POST"])
def delete_agent_by_name(name):
    if session.get("role") not in ["admin", "staff"]:
        return {"success": False, "error": "Unauthorized"}, 403

    target_user_id = request.args.get("user_id", "").strip()
    query = Agent.query.filter_by(name=name)
    if target_user_id:
        target_user = User.query.filter_by(user_id=target_user_id).first()
        if target_user:
            query = query.filter_by(user_id=target_user.id)

    agent = query.first()
    if agent:
        db.session.delete(agent)
        db.session.commit()
        return {"success": True}

    return {"success": False, "error": "Not found"}, 404

# ----------------- 6. إدارة العمليات (تسجيل، تعديل، حذف) -----------------
@app.route("/add_transaction/<user_id>", methods=["POST"])
def add_transaction(user_id):
    if session.get("role") not in ["admin", "staff"]:
        return redirect(url_for("admin_login"))

    u = User.query.filter_by(user_id=str(user_id).strip()).first()
    if u:
        agent_name = request.form.get("agent_name", "").strip()
        if not agent_name:
            agent_name = session.get("user_name", "المسؤول")

        if agent_name:
            existing_agent = Agent.query.filter_by(user_id=u.id, name=agent_name).first()
            if not existing_agent:
                new_agent = Agent(user_id=u.id, name=agent_name)
                db.session.add(new_agent)
                db.session.commit()

        trans_type = request.form.get("type", "")

        amt_str = request.form.get("amount", "").strip()
        if not amt_str:
            amt_str = request.form.get("formatted_amount", "0")
        amt_str = amt_str.replace(",", "").strip()

        try:
            amount = float(amt_str)
        except ValueError:
            amount = 0.0

        new_trans = Transaction(
            user_id=u.id,
            agent_name=agent_name,
            trans_type=trans_type,
            amount=amount
        )
        db.session.add(new_trans)
        db.session.commit()

    return redirect(request.referrer or url_for("staff_dashboard" if session.get("role") == "staff" else "admin"))

@app.route("/user/<user_id>/edit_transaction/<int:index>", methods=["GET", "POST"], endpoint="edit_transaction_page")
@app.route("/transaction/edit/<int:index>", methods=["GET", "POST"])
def edit_transaction(index, user_id=None):
    if session.get("role") not in ["admin", "staff"]:
        return redirect(url_for("admin_login"))

    trans = Transaction.query.get_or_404(index)

    if request.method == "POST":
        trans.trans_type = request.form.get("type", trans.trans_type)
        new_agent = request.form.get("agent_name", trans.agent_name).strip()
        if new_agent:
            trans.agent_name = new_agent
            if not Agent.query.filter_by(user_id=trans.user_id, name=new_agent).first():
                db.session.add(Agent(user_id=trans.user_id, name=new_agent))

        amt_str = request.form.get("amount", "0").replace(",", "").strip()
        try:
            trans.amount = float(amt_str)
        except ValueError:
            pass

        db.session.commit()

        target_user = User.query.get(trans.user_id)
        if target_user:
            return redirect(url_for("user_dashboard", user_id=target_user.user_id))
        return redirect(url_for("admin"))

    return render_template("edit_transaction.html", transaction=trans)

@app.route("/transaction/delete/<int:index>")
@app.route("/transaction/delete/<int:id>")
@app.route("/admin/transaction/delete/<int:index>")
@app.route("/admin/transaction/delete/<int:id>")
def delete_transaction(index=None, id=None):
    trans_id = index if index is not None else id
    # صلاحية حذف العمليات متاحة للمدير (admin) فقط
    if session.get("role") != "admin":
        flash("صلاحية حذف العمليات متاحة للمدير فقط", "warning")
        return redirect(request.referrer or url_for("staff_dashboard" if session.get("role") == "staff" else "admin"))

    trans = Transaction.query.get(trans_id)
    if trans:
        db.session.delete(trans)
        db.session.commit()

    return redirect(request.referrer or url_for("staff_dashboard" if session.get("role") == "staff" else "admin"))

# ----------------- 7. واجهة تفاصيل المستخدم الخاصة بالأدمن / المسؤول -----------------
@app.route("/user/<user_id>", methods=["GET", "POST"])
def user_dashboard(user_id):
    if session.get("role") not in ["admin", "staff"]:
        return redirect(url_for("admin_login"))

    u = User.query.filter_by(user_id=str(user_id).strip()).first()
    if not u:
        return "المستخدم غير موجود", 404

    total_balance = 0.0
    user_transactions = []

    for t in u.transactions:
        if "سحب" in str(t.trans_type) or "(-)" in str(t.trans_type):
            total_balance -= float(t.amount or 0)
        else:
            total_balance += float(t.amount or 0)

        user_transactions.append({
            "Row_Index": t.id,
            "Agent": t.agent_name if t.agent_name else "المدير العام",
            "Type": t.trans_type,
            "Amount": float(t.amount or 0),
            "Date": t.date.strftime("%Y-%m-%d %H:%M:%S") if t.date else ""
        })

    user_info = {
        "User_ID": u.user_id,
        "Name": u.name,
        "Profile_Image": u.profile_image,
        "Balance": total_balance
    }

    # جلب فقط أسماء مسجلي العمليات المخصصة لهذا المستخدم أو المرتبطة بعملياته
    user_agents = [a.name for a in Agent.query.filter_by(user_id=u.id).all()]
    trans_agents = [t.agent_name for t in u.transactions if t.agent_name]
    agent_names = list(dict.fromkeys(user_agents + trans_agents))

    return render_template(
        "user.html",
        user=user_info,
        transactions=user_transactions,
        agent_names=agent_names,
        user_role=session.get("role")
    )

# ----------------- 8. حساب المستخدم العادي (User View) -----------------
@app.route("/my_account")
def my_account():
    if session.get("role") != "user":
        return redirect(url_for("user_login"))

    user_id = str(session["user_id"]).strip()
    u = User.query.filter_by(user_id=user_id).first()

    if not u:
        session.clear()
        return redirect(url_for("user_login"))

    total_balance = 0.0
    user_transactions = []

    for t in u.transactions:
        if "سحب" in t.trans_type or "(-)" in t.trans_type:
            total_balance -= t.amount
        else:
            total_balance += t.amount

        user_transactions.append({
            "Agent": t.agent_name,
            "Type": t.trans_type,
            "Amount": float(t.amount or 0),
            "Date": t.date.strftime("%Y-%m-%d %H:%M:%S")
        })

    current_user = {
        "User_ID": u.user_id,
        "Name": u.name,
        "Profile_Image": u.profile_image,
        "Balance": total_balance
    }

    return render_template("user_view.html", user=current_user, transactions=user_transactions)

# ----------------- 9. رفع صورة الملف الشخصي -----------------
@app.route("/upload_profile_image/<user_id>", methods=["POST"])
def upload_profile_image(user_id):
    if session.get("role") not in ["admin", "staff"]:
        return redirect(url_for("admin_login"))

    u = User.query.filter_by(user_id=str(user_id).strip()).first()
    if u and 'profile_image' in request.files:
        file = request.files['profile_image']
        if file and file.filename != '':
            api_key = os.environ.get("IMGBB_API_KEY", "").strip()

            if api_key:
                try:
                    encoded_image = base64.b64encode(file.read()).decode("utf-8")
                    response = requests.post(
                        "https://api.imgbb.com/1/upload",
                        data={
                            "key": api_key,
                            "image": encoded_image,
                            "name": f"user_{user_id}"
                        },
                        timeout=20
                    )
                    result = response.json()
                    if response.status_code == 200 and result.get("success"):
                        u.profile_image = result["data"]["url"]
                        db.session.commit()
                        flash("تم رفع وحفظ الصورة سحابياً بنجاح", "success")
                        return redirect(request.referrer or url_for("admin"))
                    else:
                        flash("تعذر رفع الصورة إلى الخدمة السحابية، يرجى المحاولة مرة أخرى", "warning")
                except Exception:
                    flash("حدث خطأ أثناء الاتصال بخدمة رفع الصور", "danger")
            else:
                # احتياطي للتشغيل المحلي عند عدم ضبط IMGBB_API_KEY
                filename = secure_filename(file.filename)
                filename = f"user_{user_id}_{filename}"
                file.save(os.path.join(UPLOAD_FOLDER, filename))
                u.profile_image = filename
                db.session.commit()

    return redirect(request.referrer or url_for("admin"))

# ----------------- 10. ملفات التثبيت (PWA) -----------------
@app.route("/manifest.json")
def manifest():
    return send_from_directory("static", "manifest.json")

@app.route("/sw.js")
def service_worker():
    return send_from_directory("static", "sw.js")

@app.route("/change_password", methods=["GET", "POST"])
def change_password():
    if session.get("role") not in ["admin", "staff"]:
        flash("غير مصرح لك بالوصول إلى هذه الصفحة", "danger")
        return redirect(url_for("admin_login"))

    u = User.query.get(session.get("user_db_id"))
    if not u:
        return redirect(url_for("logout"))

    if request.method == "POST":
        new_username = request.form.get("new_username", "").strip()
        old_password = request.form.get("old_password", "").strip()
        new_password = request.form.get("new_password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()

        if not check_password_hash(u.password, old_password):
            return render_template("change_password.html", error="كلمة المرور الحالية غير صحيحة", current_username=u.user_id)

        if new_username and new_username != u.user_id:
            existing_user = User.query.filter_by(user_id=new_username).first()
            if existing_user:
                return render_template("change_password.html", error="اسم المستخدم الجديد مستخدم مسبقاً، اختر غيره", current_username=u.user_id)

            u.user_id = new_username
            session["user_id"] = new_username

        if new_password:
            if new_password != confirm_password:
                return render_template("change_password.html", error="كلمات المرور الجديدة غير متطابقة", current_username=u.user_id)
            u.password = generate_password_hash(new_password)

        db.session.commit()
        flash("تم تحديث البيانات بنجاح", "success")

        if u.role == "admin":
            return redirect(url_for("admin"))
        else:
            return redirect(url_for("staff_dashboard"))

    return render_template("change_password.html", current_username=u.user_id)

if __name__ == "__main__":
    app.run(debug=True)