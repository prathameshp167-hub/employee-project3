import os
import math
import sqlite3
from flask import Flask, g, render_template, request, redirect, url_for, flash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, "db.sqlite")

app = Flask(__name__)
app.secret_key = "change-this-secret-key"   # needed for flash messages

DEPARTMENTS = ["Engineering", "HR", "Finance", "Marketing", "Sales", "Support"]
PER_PAGE = 5

SAMPLE = [
    ("Aarav Sharma", "Engineering", "Software Engineer", 85000),
    ("Diya Patel", "HR", "HR Manager", 62000),
    ("Rohan Mehta", "Finance", "Accountant", 58000),
    ("Ananya Rao", "Marketing", "Content Strategist", 54000),
    ("Kabir Singh", "Sales", "Sales Executive", 48000),
    ("Isha Nair", "Support", "Support Lead", 46000),
    ("Vihaan Joshi", "Engineering", "Backend Developer", 92000),
    ("Meera Iyer", "Engineering", "UI Designer", 70000),
    ("Arjun Das", "Finance", "Financial Analyst", 66000),
    ("Sana Khan", "HR", "Recruiter", 45000),
    ("Neil Verma", "Sales", "Account Manager", 61000),
    ("Tara Menon", "Marketing", "SEO Specialist", 50000),
    ("Yash Kulkarni", "Engineering", "DevOps Engineer", 98000),
    ("Pooja Reddy", "Support", "Support Agent", 36000),
    ("Rahul Gupta", "Finance", "Auditor", 72000),
    ("Nisha Bose", "Sales", "Sales Manager", 80000),
    ("Dev Malhotra", "Engineering", "QA Engineer", 64000),
    ("Kavya Pillai", "HR", "HR Assistant", 34000),
    ("Imran Shaikh", "Support", "Support Agent", 35000),
    ("Riya Kapoor", "Marketing", "Marketing Manager", 78000),
    ("Sameer Desai", "Engineering", "Data Engineer", 95000),
    ("Lata Hegde", "Finance", "Payroll Officer", 52000),
    ("Tushar Naik", "Sales", "Sales Executive", 47000),
]


# ---------- Database helpers ----------
def init_db():
    """Delete db.sqlite if it exists, then create it again with sample data."""
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE employees (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT NOT NULL,
            email      TEXT NOT NULL UNIQUE,
            department TEXT NOT NULL,
            position   TEXT NOT NULL,
            salary     REAL NOT NULL
        )
    """)
    for name, dept, pos, sal in SAMPLE:
        email = name.lower().replace(" ", ".") + "@company.com"
        conn.execute(
            "INSERT INTO employees (name, email, department, position, salary) VALUES (?, ?, ?, ?, ?)",
            (name, email, dept, pos, sal),
        )
    conn.commit()
    conn.close()


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ---------- Helpers ----------
def read_form():
    """Validate the form fields. Returns (data, error_message)."""
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    department = request.form.get("department", "")
    position = request.form.get("position", "").strip()
    salary_raw = request.form.get("salary", "").strip()

    if not name or not email or not position or not salary_raw:
        return None, "All fields are required."
    if len(name) > 60 or len(position) > 60 or len(email) > 80:
        return None, "One of the fields is too long."
    if "@" not in email or "." not in email.split("@")[-1]:
        return None, "Please enter a valid email address."
    if department not in DEPARTMENTS:
        return None, "Please choose a valid department."
    try:
        salary = float(salary_raw)
    except ValueError:
        return None, "Salary must be a number."
    if salary < 0 or salary > 10_000_000:
        return None, "Salary is out of range."

    return (name, email, department, position, salary), None


def go_back():
    """Redirect to the page the user came from (keeps search, filter and page)."""
    nxt = request.form.get("next", "/")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = url_for("index")
    return redirect(nxt)


# ---------- Routes ----------
@app.route("/")
def index():
    q = request.args.get("q", "").strip()
    dept = request.args.get("dept", "")
    page = request.args.get("page", 1, type=int)

    # Build the WHERE clause for search + filter
    where, params = [], []
    if q:
        where.append("(name LIKE ? OR email LIKE ? OR position LIKE ?)")
        params += [f"%{q}%"] * 3
    if dept in DEPARTMENTS:
        where.append("department = ?")
        params.append(dept)
    clause = ("WHERE " + " AND ".join(where)) if where else ""

    db = get_db()
    total = db.execute(f"SELECT COUNT(*) FROM employees {clause}", params).fetchone()[0]
    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(page, 1), pages)

    employees = db.execute(
        f"SELECT * FROM employees {clause} ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [PER_PAGE, (page - 1) * PER_PAGE],
    ).fetchall()

    return render_template(
        "index.html",
        employees=employees, total=total, page=page, pages=pages,
        q=q, dept=dept, departments=DEPARTMENTS,
    )


# CREATE
@app.route("/add", methods=["POST"])
def add():
    data, error = read_form()
    if error:
        flash(error, "danger")
    else:
        try:
            db = get_db()
            db.execute(
                "INSERT INTO employees (name, email, department, position, salary) VALUES (?, ?, ?, ?, ?)",
                data,
            )
            db.commit()
            flash("Employee added.", "success")
        except sqlite3.IntegrityError:
            flash("That email is already registered.", "danger")
    return redirect(url_for("index"))


# UPDATE
@app.route("/edit/<int:emp_id>", methods=["POST"])
def edit(emp_id):
    data, error = read_form()
    if error:
        flash(error, "danger")
    else:
        try:
            db = get_db()
            db.execute(
                "UPDATE employees SET name=?, email=?, department=?, position=?, salary=? WHERE id=?",
                data + (emp_id,),
            )
            db.commit()
            flash("Employee updated.", "success")
        except sqlite3.IntegrityError:
            flash("That email is already used by another employee.", "danger")
    return go_back()


# DELETE
@app.route("/delete/<int:emp_id>", methods=["POST"])
def delete(emp_id):
    db = get_db()
    db.execute("DELETE FROM employees WHERE id = ?", (emp_id,))
    db.commit()
    flash("Employee deleted.", "warning")
    return go_back()


if __name__ == "__main__":
    init_db()
    app.run(debug=True, use_reloader=False)