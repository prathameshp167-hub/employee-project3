import math
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from flask import (
    Flask, render_template, request, redirect, url_for,
    g, flash, session, abort,
)

app = Flask(__name__)
app.secret_key = os.urandom(24)  # sessions/CSRF reset on restart (fine for a project)

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATABASE = os.path.join(BASE_DIR, "db.sqlite")

# ---------- Settings ----------
PER_PAGE = 5
LOAN_DAYS = 14            # standard borrowing period
MAX_LOAN_DAYS = 30        # longest due date allowed
FINE_PER_DAY = 5          # Rs. 5 per overdue day
MAX_ACTIVE_ISSUES = 3     # books one student can hold at the same time
MAX_BACKDATE_DAYS = 365   # issue date cannot be older than this

CATEGORIES = [
    "Computer Science", "Fiction", "Science", "Mathematics", "History",
    "Literature", "Biography", "Commerce", "Self-Help",
]
DEPARTMENTS = ["BCA", "BBA", "B.Com", "B.Sc", "BA", "MCA"]
SEMESTERS = [f"Semester {n}" for n in range(1, 9)]

# ---------- Validation patterns (used with fullmatch) ----------
# Letters (any language, incl. Devanagari), spaces, . ' -
NAME_RE = re.compile(
    r"(?:[^\W\d_]|[\u0900-\u097F])(?:[^\W\d_]|[\u0900-\u097F]|[ .'\-])*"
)
TEXT_RE = re.compile(r"\w[\w .,:;'&()/!?\-]*")           # titles, publishers
ADDRESS_RE = re.compile(r"[\w .,:;#'&()/\-]+")
EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}"
)
PHONE_RE = re.compile(r"[6-9][0-9]{9}")                    # Indian mobile number
PRICE_RE = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,2})?")
DIGITS_RE = re.compile(r"[0-9]+")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
LIKE_ESCAPE = "\\"

# Query-string keys kept when redirecting back to a list page
LIST_KEYS = {
    "books": ["q", "category", "availability", "page"],
    "students": ["q", "department", "page"],
    "issues": ["q", "status", "page"],
}
EDITABLE_TABLES = {"books": "books", "students": "students"}


# ---------- CSRF protection ----------
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "").encode()
        expected = session.get("_csrf", "").encode()
        if not expected or not secrets.compare_digest(sent, expected):
            abort(400, "Invalid or missing CSRF token. Please reload the page.")


# ---------- Database helpers ----------
def get_db():
    """One connection per request. Autocommit mode; transactions are explicit."""
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE, isolation_level=None)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def transaction(db):
    """BEGIN ... COMMIT, or ROLLBACK if anything fails."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise


@app.errorhandler(sqlite3.Error)
def handle_db_error(error):
    if request.method == "POST":
        flash("A database error occurred. Please try again.", "danger")
        return redirect(url_for("books"))
    return "A database error occurred. Please try again.", 500


# ---------- ISBN helpers ----------
def make_isbn13(prefix12):
    """Add the correct check digit to a 12-digit prefix (used for sample data)."""
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(prefix12))
    return prefix12 + str((10 - total % 10) % 10)


def valid_isbn(code):
    """Validate ISBN-13 or ISBN-10 including the check digit."""
    if len(code) == 13 and DIGITS_RE.fullmatch(code):
        total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(code))
        return total % 10 == 0
    if len(code) == 10 and re.fullmatch(r"[0-9]{9}[0-9X]", code):
        total = sum((10 if ch == "X" else int(ch)) * (10 - i) for i, ch in enumerate(code))
        return total % 11 == 0
    return False


# ---------- Database creation + sample data ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL CHECK (length(title) BETWEEN 2 AND 150),
    author TEXT NOT NULL CHECK (length(author) BETWEEN 2 AND 100),
    publisher TEXT NOT NULL CHECK (length(publisher) BETWEEN 2 AND 100),
    isbn TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    pub_year INTEGER NOT NULL CHECK (pub_year BETWEEN 1800 AND 2100),
    total_qty INTEGER NOT NULL CHECK (total_qty >= 1),
    available_qty INTEGER NOT NULL CHECK (available_qty >= 0 AND available_qty <= total_qty),
    price REAL NOT NULL CHECK (price > 0)
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL CHECK (length(full_name) BETWEEN 2 AND 100),
    phone TEXT NOT NULL UNIQUE CHECK (length(phone) = 10),
    email TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(email) <= 100),
    department TEXT NOT NULL,
    semester TEXT NOT NULL,
    address TEXT NOT NULL CHECK (length(address) BETWEEN 5 AND 200),
    reg_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(id),
    book_id INTEGER NOT NULL REFERENCES books(id),
    issue_date TEXT NOT NULL,
    due_date TEXT NOT NULL,
    return_date TEXT,
    fine INTEGER NOT NULL DEFAULT 0,
    CHECK (due_date > issue_date),
    CHECK (return_date IS NULL OR return_date >= issue_date)
);
"""


def init_db():
    """Create tables if they do not exist; insert sample data on the very first run."""
    conn = sqlite3.connect(DATABASE)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)

    has_data = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0] or \
        conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
    if not has_data:
        today = date.today()

        sample_books = [
            ("Python Crash Course", "Eric Matthes", "No Starch Press", "Computer Science", 2019, 4, 799),
            ("Database System Concepts", "Abraham Silberschatz", "McGraw Hill", "Computer Science", 2019, 3, 950),
            ("Wings of Fire", "A. P. J. Abdul Kalam", "Universities Press", "Biography", 1999, 5, 250),
            ("The Guide", "R. K. Narayan", "Indian Thought Publications", "Fiction", 1958, 3, 220),
            ("A Brief History of Time", "Stephen Hawking", "Bantam Books", "Science", 1988, 2, 399),
            ("Discrete Mathematics", "Kenneth H. Rosen", "McGraw Hill", "Mathematics", 2018, 3, 700),
            ("India After Gandhi", "Ramachandra Guha", "Picador", "History", 2007, 2, 650),
            ("Mrityunjay", "Shivaji Sawant", "Continental Prakashan", "Literature", 1967, 3, 450),
            ("Atomic Habits", "James Clear", "Penguin Random House", "Self-Help", 2018, 4, 499),
            ("Financial Accounting", "T. S. Grewal", "Sultan Chand", "Commerce", 2020, 2, 575),
        ]
        for i, (title, author, pub, cat, year, qty, price) in enumerate(sample_books, start=1):
            conn.execute(
                "INSERT INTO books (title, author, publisher, isbn, category, pub_year, "
                "total_qty, available_qty, price) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (title, author, pub, make_isbn13(f"97881{i:07d}"), cat, year, qty, qty, price),
            )

        sample_students = [
            ("Asha Patil", "9876543210", "asha.patil@example.com", "BCA", "Semester 5", "Shivaji Nagar, Kolhapur, Maharashtra"),
            ("Rahul Kulkarni", "9876501234", "rahul.k@example.com", "BCA", "Semester 3", "Tilak Road, Pune, Maharashtra"),
            ("Sneha Joshi", "9123456780", "sneha.joshi@example.com", "BBA", "Semester 4", "Gandhi Chowk, Satara, Maharashtra"),
            ("Vikram Rao", "9988776655", "vikram.rao@example.com", "B.Com", "Semester 2", "MG Road, Sangli, Maharashtra"),
            ("Priya Nair", "9090909090", "priya.nair@example.com", "B.Sc", "Semester 6", "Station Road, Solapur, Maharashtra"),
            ("Arjun Mehta", "8812345678", "arjun.mehta@example.com", "MCA", "Semester 1", "College Road, Nashik, Maharashtra"),
            ("Kavya Shetty", "7700112233", "kavya.shetty@example.com", "BCA", "Semester 1", "Market Yard, Kolhapur, Maharashtra"),
            ("Manoj Desai", "9345678901", "manoj.desai@example.com", "BA", "Semester 3", "Nehru Nagar, Satara, Maharashtra"),
        ]
        for idx, (name, phone, email, dept, sem, addr) in enumerate(sample_students):
            reg = (today - timedelta(days=170 - idx * 15)).isoformat()
            conn.execute(
                "INSERT INTO students (full_name, phone, email, department, semester, address, reg_date) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, phone, email, dept, sem, addr, reg),
            )

        # (student_id, book_id, issued N days ago, returned N days ago or None)
        sample_issues = [
            (1, 1, 140, 128), (2, 2, 120, 100), (3, 3, 100, 90), (4, 4, 85, 70),
            (5, 5, 70, 60), (6, 6, 55, 38), (7, 7, 40, 30), (8, 8, 30, 20),
            (1, 9, 22, 10),
            (2, 10, 8, None), (3, 1, 6, None), (4, 2, 30, None),
            (5, 3, 20, None), (6, 4, 3, None),
        ]
        for sid, bid, issued_ago, returned_ago in sample_issues:
            issue_d = today - timedelta(days=issued_ago)
            due_d = issue_d + timedelta(days=LOAN_DAYS)
            ret_d = today - timedelta(days=returned_ago) if returned_ago is not None else None
            fine = max(0, (ret_d - due_d).days) * FINE_PER_DAY if ret_d else 0
            conn.execute(
                "INSERT INTO issues (student_id, book_id, issue_date, due_date, return_date, fine) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, bid, issue_d.isoformat(), due_d.isoformat(),
                 ret_d.isoformat() if ret_d else None, fine),
            )

        # Available quantity = total quantity - copies currently issued
        conn.execute(
            "UPDATE books SET available_qty = total_qty - "
            "(SELECT COUNT(*) FROM issues WHERE issues.book_id = books.id AND issues.return_date IS NULL)"
        )

    conn.commit()
    conn.close()


# ---------- General helpers ----------
def parse_date(text):
    if not DATE_RE.fullmatch(text or ""):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def like_pattern(text):
    """Escape LIKE wildcards so % and _ are matched literally."""
    escaped = (
        text.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    return f"%{escaped}%"


def search_clause(q, text_cols, id_cols):
    """Build a parameterized search condition (column names are internal constants)."""
    pattern = like_pattern(q)
    parts = [f"{c} LIKE ? ESCAPE '{LIKE_ESCAPE}'" for c in text_cols]
    params = [pattern] * len(text_cols)
    for c in id_cols:
        parts.append(f"CAST({c} AS TEXT) = ?")
        params.append(q)
    return "(" + " OR ".join(parts) + ")", params


def paginate(db, count_sql, params, page):
    total = db.execute(count_sql, params).fetchone()[0]
    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(page, 1), pages)
    return total, pages, page, (page - 1) * PER_PAGE


def issue_view(row, today):
    """Add status, overdue days and fine to an issue row (fine = overdue days x Rs. 5)."""
    d = dict(row)
    due = date.fromisoformat(d["due_date"])
    if d["return_date"]:
        d["status"] = "Returned"
        d["overdue_days"] = max(0, (date.fromisoformat(d["return_date"]) - due).days)
        # d["fine"] is the amount stored when the book was returned
    else:
        days = max(0, (today - due).days)
        d["status"] = "Overdue" if days > 0 else "Issued"
        d["overdue_days"] = days
        d["fine"] = days * FINE_PER_DAY
    return d


def back_to_list(section):
    """Redirect to a list page, keeping the current search, filter and page."""
    params = {k: request.args.get(k) or None for k in LIST_KEYS[section]}
    return redirect(url_for(section, **params))


# ---------- Validation ----------
def validate_book(exclude_id=None):
    f = request.form
    data = {
        "title": " ".join(f.get("title", "").split()),
        "author": " ".join(f.get("author", "").split()),
        "publisher": " ".join(f.get("publisher", "").split()),
        "isbn": re.sub(r"[\s\-]", "", f.get("isbn", "")).upper(),
        "category": f.get("category", "").strip(),
        "pub_year": f.get("pub_year", "").strip(),
        "total_qty": f.get("total_qty", "").strip(),
        "price": f.get("price", "").strip(),
    }
    errors = {}

    if not data["title"]:
        errors["title"] = "Book title is required."
    elif not 2 <= len(data["title"]) <= 150:
        errors["title"] = "Title must be 2 to 150 characters."
    elif not TEXT_RE.fullmatch(data["title"]):
        errors["title"] = "Title contains invalid characters."

    if not data["author"]:
        errors["author"] = "Author name is required."
    elif not 2 <= len(data["author"]) <= 100:
        errors["author"] = "Author name must be 2 to 100 characters."
    elif not NAME_RE.fullmatch(data["author"]):
        errors["author"] = "Author may contain only letters, spaces, . ' and -."

    if not data["publisher"]:
        errors["publisher"] = "Publisher is required."
    elif not 2 <= len(data["publisher"]) <= 100:
        errors["publisher"] = "Publisher must be 2 to 100 characters."
    elif not TEXT_RE.fullmatch(data["publisher"]):
        errors["publisher"] = "Publisher contains invalid characters."

    if not data["isbn"]:
        errors["isbn"] = "ISBN is required."
    elif not valid_isbn(data["isbn"]):
        errors["isbn"] = "Enter a valid 10 or 13 digit ISBN (the check digit must be correct)."
    else:
        dup = get_db().execute(
            "SELECT id FROM books WHERE isbn = ? AND id IS NOT ?", (data["isbn"], exclude_id)
        ).fetchone()
        if dup:
            errors["isbn"] = "A book with this ISBN already exists."

    if not data["category"]:
        errors["category"] = "Please select a category."
    elif data["category"] not in CATEGORIES:
        errors["category"] = "Invalid category."

    year = None
    if not data["pub_year"]:
        errors["pub_year"] = "Publication year is required."
    elif not DIGITS_RE.fullmatch(data["pub_year"]):
        errors["pub_year"] = "Year must be a number."
    else:
        year = int(data["pub_year"])
        if not 1800 <= year <= date.today().year:
            errors["pub_year"] = f"Year must be between 1800 and {date.today().year}."

    qty = None
    if not data["total_qty"]:
        errors["total_qty"] = "Quantity is required."
    elif not DIGITS_RE.fullmatch(data["total_qty"]):
        errors["total_qty"] = "Quantity must be a whole number."
    else:
        qty = int(data["total_qty"])
        if not 1 <= qty <= 500:
            errors["total_qty"] = "Quantity must be between 1 and 500."

    price = None
    if not data["price"]:
        errors["price"] = "Price is required."
    elif not PRICE_RE.fullmatch(data["price"]):
        errors["price"] = "Enter a valid price (up to 2 decimal places)."
    else:
        price = float(data["price"])
        if price <= 0:
            errors["price"] = "Price must be greater than 0."

    if not errors:
        data["pub_year"], data["total_qty"], data["price"] = year, qty, price
    return data, errors


def validate_student(exclude_id=None):
    f = request.form
    data = {
        "full_name": " ".join(f.get("full_name", "").split()),
        "phone": re.sub(r"[ \-]", "", f.get("phone", "")),
        "email": f.get("email", "").strip().lower(),
        "department": f.get("department", "").strip(),
        "semester": f.get("semester", "").strip(),
        "address": " ".join(f.get("address", "").split()),
    }
    errors = {}
    db = get_db()

    if not data["full_name"]:
        errors["full_name"] = "Full name is required."
    elif not 2 <= len(data["full_name"]) <= 100:
        errors["full_name"] = "Name must be 2 to 100 characters."
    elif not NAME_RE.fullmatch(data["full_name"]):
        errors["full_name"] = "Name may contain only letters, spaces, . ' and -, and must start with a letter."

    if not data["phone"]:
        errors["phone"] = "Phone number is required."
    elif not PHONE_RE.fullmatch(data["phone"]):
        errors["phone"] = "Enter a 10-digit Indian mobile number starting with 6, 7, 8 or 9."
    elif db.execute("SELECT 1 FROM students WHERE phone = ? AND id IS NOT ?",
                    (data["phone"], exclude_id)).fetchone():
        errors["phone"] = "This phone number is already registered."

    if not data["email"]:
        errors["email"] = "Email is required."
    elif len(data["email"]) > 100:
        errors["email"] = "Email must be at most 100 characters."
    elif ".." in data["email"] or not EMAIL_RE.fullmatch(data["email"]):
        errors["email"] = "Enter a valid email address."
    elif db.execute("SELECT 1 FROM students WHERE email = ? AND id IS NOT ?",
                    (data["email"], exclude_id)).fetchone():
        errors["email"] = "This email is already registered."

    if not data["department"]:
        errors["department"] = "Please select a department."
    elif data["department"] not in DEPARTMENTS:
        errors["department"] = "Invalid department."

    if not data["semester"]:
        errors["semester"] = "Please select a class / semester."
    elif data["semester"] not in SEMESTERS:
        errors["semester"] = "Invalid class / semester."

    if not data["address"]:
        errors["address"] = "Address is required."
    elif not 5 <= len(data["address"]) <= 200:
        errors["address"] = "Address must be 5 to 200 characters."
    elif not ADDRESS_RE.fullmatch(data["address"]):
        errors["address"] = "Address contains invalid characters."

    return data, errors


def validate_issue():
    """
    Validate the issue form. On success returns typed values and a due date
    (14 days after the issue date when the due date is left empty).
    """
    db = get_db()
    today = date.today()
    data = {k: request.form.get(k, "").strip()
            for k in ("student_id", "book_id", "issue_date", "due_date")}
    errors = {}

    student_id = None
    if not DIGITS_RE.fullmatch(data["student_id"]):
        errors["student_id"] = "Please select a student."
    else:
        student_id = int(data["student_id"])
        if db.execute("SELECT 1 FROM students WHERE id = ?", (student_id,)).fetchone() is None:
            errors["student_id"] = "Selected student does not exist."

    book_id = None
    if not DIGITS_RE.fullmatch(data["book_id"]):
        errors["book_id"] = "Please select a book."
    else:
        book_id = int(data["book_id"])
        book = db.execute("SELECT available_qty FROM books WHERE id = ?", (book_id,)).fetchone()
        if book is None:
            errors["book_id"] = "Selected book does not exist."
        elif book["available_qty"] < 1:
            errors["book_id"] = "No copies of this book are available right now."

    # Issue date
    issue_date = parse_date(data["issue_date"])
    if not data["issue_date"]:
        errors["issue_date"] = "Issue date is required."
    elif issue_date is None:
        errors["issue_date"] = "Enter a valid issue date."
    elif issue_date > today:
        errors["issue_date"] = "Issue date cannot be in the future."
    elif issue_date < today - timedelta(days=MAX_BACKDATE_DAYS):
        errors["issue_date"] = f"Issue date cannot be older than {MAX_BACKDATE_DAYS} days."
    good_issue_date = issue_date is not None and "issue_date" not in errors

    # Due date (optional: defaults to issue date + 14 days)
    due_date = None
    if data["due_date"]:
        due_date = parse_date(data["due_date"])
        if due_date is None:
            errors["due_date"] = "Enter a valid due date."
        elif good_issue_date and due_date <= issue_date:
            errors["due_date"] = "Due date must be after the issue date."
        elif good_issue_date and (due_date - issue_date).days > MAX_LOAN_DAYS:
            errors["due_date"] = f"Due date can be at most {MAX_LOAN_DAYS} days after the issue date."
    elif good_issue_date:
        due_date = issue_date + timedelta(days=LOAN_DAYS)

    # Business rules
    if "student_id" not in errors and "book_id" not in errors:
        active = db.execute(
            "SELECT COUNT(*) FROM issues WHERE student_id = ? AND return_date IS NULL",
            (student_id,),
        ).fetchone()[0]
        if active >= MAX_ACTIVE_ISSUES:
            errors["student_id"] = f"This student already has {MAX_ACTIVE_ISSUES} books issued (the limit)."
        elif db.execute(
            "SELECT 1 FROM issues WHERE student_id = ? AND book_id = ? AND return_date IS NULL",
            (student_id, book_id),
        ).fetchone():
            errors["book_id"] = "This student already has a copy of this book."

    if not errors:
        data = {
            "student_id": student_id,
            "book_id": book_id,
            "issue_date": issue_date.isoformat(),
            "due_date": due_date.isoformat(),
        }
    return data, errors


# ---------- Page rendering (books / students / issues) ----------
def render_section(section, form=None, errors=None, edit_id=None, status=200):
    db = get_db()
    today = date.today()
    today_s = today.isoformat()

    q = request.args.get("q", "").strip()[:100]
    page = request.args.get("page", 1, type=int) or 1
    where, params = [], []
    extra = {}

    if section == "books":
        category = request.args.get("category", "").strip()
        if category not in CATEGORIES:
            category = ""
        availability = request.args.get("availability", "").strip()
        if availability not in ("available", "out"):
            availability = ""

        if q:
            sc, sp = search_clause(q, ["title", "author", "category", "isbn"], ["id"])
            where.append(sc)
            params += sp
        if category:
            where.append("category = ?")
            params.append(category)
        if availability == "available":
            where.append("available_qty > 0")
        elif availability == "out":
            where.append("available_qty = 0")
        clause = "WHERE " + " AND ".join(where) if where else ""

        total, pages, page, offset = paginate(db, f"SELECT COUNT(*) FROM books {clause}", params, page)
        rows = db.execute(
            f"SELECT * FROM books {clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [PER_PAGE, offset],
        ).fetchall()
        args = {"q": q or None, "category": category or None, "availability": availability or None}
        default_form = {"title": "", "author": "", "publisher": "", "isbn": "",
                        "category": "", "pub_year": "", "total_qty": "", "price": ""}
        extra = {"category": category, "availability": availability}

    elif section == "students":
        department = request.args.get("department", "").strip()
        if department not in DEPARTMENTS:
            department = ""

        if q:
            sc, sp = search_clause(q, ["full_name", "phone", "email", "department"], ["id"])
            where.append(sc)
            params += sp
        if department:
            where.append("department = ?")
            params.append(department)
        clause = "WHERE " + " AND ".join(where) if where else ""

        total, pages, page, offset = paginate(db, f"SELECT COUNT(*) FROM students {clause}", params, page)
        rows = db.execute(
            f"SELECT * FROM students {clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [PER_PAGE, offset],
        ).fetchall()
        args = {"q": q or None, "department": department or None}
        default_form = {"full_name": "", "phone": "", "email": "",
                        "department": "", "semester": "", "address": ""}
        extra = {"department": department}

    else:  # issues
        status_filter = request.args.get("status", "").strip()
        if status_filter not in ("issued", "overdue", "returned"):
            status_filter = ""

        if q:
            sc, sp = search_clause(q, ["s.full_name", "b.title"], ["i.id", "i.student_id", "i.book_id"])
            where.append(sc)
            params += sp
        if status_filter == "returned":
            where.append("i.return_date IS NOT NULL")
        elif status_filter == "overdue":
            where.append("i.return_date IS NULL AND i.due_date < ?")
            params.append(today_s)
        elif status_filter == "issued":
            where.append("i.return_date IS NULL AND i.due_date >= ?")
            params.append(today_s)
        clause = "WHERE " + " AND ".join(where) if where else ""

        joins = "FROM issues i JOIN students s ON s.id = i.student_id JOIN books b ON b.id = i.book_id"
        total, pages, page, offset = paginate(db, f"SELECT COUNT(*) {joins} {clause}", params, page)
        rows = [
            issue_view(r, today)
            for r in db.execute(
                f"SELECT i.*, s.full_name, b.title {joins} {clause} "
                f"ORDER BY i.id DESC LIMIT ? OFFSET ?",
                params + [PER_PAGE, offset],
            ).fetchall()
        ]
        args = {"q": q or None, "status": status_filter or None}
        default_form = {"student_id": "", "book_id": "", "issue_date": today_s, "due_date": ""}
        extra = {
            "status_filter": status_filter,
            "students_all": db.execute("SELECT id, full_name FROM students ORDER BY full_name").fetchall(),
            "books_avail": db.execute(
                "SELECT id, title, available_qty FROM books WHERE available_qty > 0 ORDER BY title"
            ).fetchall(),
            "pending": db.execute("SELECT COUNT(*) FROM issues WHERE return_date IS NULL").fetchone()[0],
            "overdue_count": db.execute(
                "SELECT COUNT(*) FROM issues WHERE return_date IS NULL AND due_date < ?", (today_s,)
            ).fetchone()[0],
        }

    html = render_template(
        "index.html",
        section=section, rows=rows, q=q, page=page, pages=pages, total=total, args=args,
        form=form or default_form, errors=errors or {}, edit_id=edit_id,
        today=today_s, current_year=today.year,
        categories=CATEGORIES, departments=DEPARTMENTS, semesters=SEMESTERS,
        fine_per_day=FINE_PER_DAY, loan_days=LOAN_DAYS, **extra,
    )
    return html, status


def list_page(section):
    """Shared GET handler; loads the row into the form when ?edit=<id> is present."""
    edit_id = request.args.get("edit", type=int)
    form = None
    if edit_id and section in EDITABLE_TABLES:
        row = get_db().execute(
            f"SELECT * FROM {EDITABLE_TABLES[section]} WHERE id = ?", (edit_id,)
        ).fetchone()
        if row is None:
            flash("That record no longer exists.", "warning")
            return back_to_list(section)
        form = dict(row)
    return render_section(section, form=form, edit_id=edit_id)


# ---------- Pages ----------
@app.route("/")
def index():
    return redirect(url_for("books"))


@app.route("/books")
def books():
    return list_page("books")


@app.route("/students")
def students():
    return list_page("students")


@app.route("/issues")
def issues():
    return list_page("issues")


# ---------- Books: create / update / delete ----------
@app.route("/books/add", methods=["POST"])
def add_book():
    data, errors = validate_book()
    if errors:
        return render_section("books", form=data, errors=errors, status=400)
    try:
        get_db().execute(
            "INSERT INTO books (title, author, publisher, isbn, category, pub_year, "
            "total_qty, available_qty, price) VALUES (:title, :author, :publisher, :isbn, "
            ":category, :pub_year, :total_qty, :total_qty, :price)",
            data,
        )
    except sqlite3.IntegrityError:
        errors["isbn"] = "A book with this ISBN already exists."
        return render_section("books", form=data, errors=errors, status=400)
    flash("Book added successfully.", "success")
    return redirect(url_for("books"))


@app.route("/books/update/<int:book_id>", methods=["POST"])
def update_book(book_id):
    db = get_db()
    if db.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone() is None:
        flash("That book no longer exists.", "warning")
        return back_to_list("books")

    data, errors = validate_book(exclude_id=book_id)
    if errors:
        return render_section("books", form=data, errors=errors, edit_id=book_id, status=400)

    try:
        with transaction(db):
            row = db.execute(
                "SELECT total_qty, available_qty FROM books WHERE id = ?", (book_id,)
            ).fetchone()
            issued = row["total_qty"] - row["available_qty"]  # copies currently with students
            if data["total_qty"] < issued:
                errors["total_qty"] = (
                    f"{issued} cop{'y is' if issued == 1 else 'ies are'} currently issued, "
                    f"so the total cannot be less than {issued}."
                )
            else:
                db.execute(
                    "UPDATE books SET title = :title, author = :author, publisher = :publisher, "
                    "isbn = :isbn, category = :category, pub_year = :pub_year, "
                    "total_qty = :total_qty, available_qty = :available, price = :price "
                    "WHERE id = :id",
                    {**data, "available": data["total_qty"] - issued, "id": book_id},
                )
    except sqlite3.IntegrityError:
        errors["isbn"] = "A book with this ISBN already exists."

    if errors:
        return render_section("books", form=data, errors=errors, edit_id=book_id, status=400)
    flash("Book updated successfully.", "success")
    return back_to_list("books")


@app.route("/books/delete/<int:book_id>", methods=["POST"])
def delete_book(book_id):
    db = get_db()
    with transaction(db):
        used = db.execute("SELECT COUNT(*) FROM issues WHERE book_id = ?", (book_id,)).fetchone()[0]
        if used:
            message = ("Cannot delete: this book has issue records.", "danger")
        elif db.execute("DELETE FROM books WHERE id = ?", (book_id,)).rowcount:
            message = ("Book deleted.", "success")
        else:
            message = ("That book no longer exists.", "warning")
    flash(*message)
    return back_to_list("books")


# ---------- Students: create / update / delete ----------
@app.route("/students/add", methods=["POST"])
def add_student():
    data, errors = validate_student()
    if errors:
        return render_section("students", form=data, errors=errors, status=400)
    try:
        get_db().execute(
            "INSERT INTO students (full_name, phone, email, department, semester, address, reg_date) "
            "VALUES (:full_name, :phone, :email, :department, :semester, :address, :reg_date)",
            {**data, "reg_date": date.today().isoformat()},
        )
    except sqlite3.IntegrityError:
        errors["email"] = "This email or phone number is already registered."
        return render_section("students", form=data, errors=errors, status=400)
    flash("Student added successfully.", "success")
    return redirect(url_for("students"))


@app.route("/students/update/<int:student_id>", methods=["POST"])
def update_student(student_id):
    db = get_db()
    if db.execute("SELECT 1 FROM students WHERE id = ?", (student_id,)).fetchone() is None:
        flash("That student no longer exists.", "warning")
        return back_to_list("students")

    data, errors = validate_student(exclude_id=student_id)
    if errors:
        return render_section("students", form=data, errors=errors, edit_id=student_id, status=400)
    try:
        db.execute(
            "UPDATE students SET full_name = :full_name, phone = :phone, email = :email, "
            "department = :department, semester = :semester, address = :address WHERE id = :id",
            {**data, "id": student_id},
        )
    except sqlite3.IntegrityError:
        errors["email"] = "This email or phone number is already registered."
        return render_section("students", form=data, errors=errors, edit_id=student_id, status=400)
    flash("Student updated successfully.", "success")
    return back_to_list("students")


@app.route("/students/delete/<int:student_id>", methods=["POST"])
def delete_student(student_id):
    db = get_db()
    with transaction(db):
        used = db.execute("SELECT COUNT(*) FROM issues WHERE student_id = ?", (student_id,)).fetchone()[0]
        if used:
            message = ("Cannot delete: this student has issue records.", "danger")
        elif db.execute("DELETE FROM students WHERE id = ?", (student_id,)).rowcount:
            message = ("Student deleted.", "success")
        else:
            message = ("That student no longer exists.", "warning")
    flash(*message)
    return back_to_list("students")


# ---------- Issue a book ----------
@app.route("/issues/issue", methods=["POST"])
def issue_book():
    data, errors = validate_issue()
    if errors:
        return render_section("issues", form=data, errors=errors, status=400)

    db = get_db()
    out_of_stock = False
    with transaction(db):
        # Reduce stock only if a copy is still available (protects against two users at once)
        cur = db.execute(
            "UPDATE books SET available_qty = available_qty - 1 WHERE id = ? AND available_qty > 0",
            (data["book_id"],),
        )
        if cur.rowcount == 0:
            out_of_stock = True
        else:
            db.execute(
                "INSERT INTO issues (student_id, book_id, issue_date, due_date) VALUES (?, ?, ?, ?)",
                (data["student_id"], data["book_id"], data["issue_date"], data["due_date"]),
            )

    if out_of_stock:
        errors["book_id"] = "No copies of this book are available right now."
        return render_section("issues", form={k: str(v) for k, v in data.items()},
                              errors=errors, status=400)
    flash(f"Book issued successfully. Due date: {data['due_date']}.", "success")
    return redirect(url_for("issues"))


# ---------- Return a book ----------
@app.route("/issues/return/<int:issue_id>", methods=["POST"])
def return_book(issue_id):
    db = get_db()
    issue = db.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
    if issue is None:
        flash("That issue record does not exist.", "warning")
        return back_to_list("issues")
    if issue["return_date"]:
        flash("This book has already been returned.", "warning")
        return back_to_list("issues")

    text = request.form.get("return_date", "").strip()
    return_date = parse_date(text)
    issue_date = date.fromisoformat(issue["issue_date"])
    error = None
    if not text:
        error = "Return date is required."
    elif return_date is None:
        error = "Enter a valid return date."
    elif return_date > date.today():
        error = "Return date cannot be in the future."
    elif return_date < issue_date:
        error = "Return date cannot be before the issue date."
    if error:
        flash(error, "danger")
        return back_to_list("issues")

    due = date.fromisoformat(issue["due_date"])
    overdue_days = max(0, (return_date - due).days)
    fine = overdue_days * FINE_PER_DAY

    done = False
    with transaction(db):
        cur = db.execute(
            "UPDATE issues SET return_date = ?, fine = ? WHERE id = ? AND return_date IS NULL",
            (return_date.isoformat(), fine, issue_id),
        )
        if cur.rowcount:
            db.execute(
                "UPDATE books SET available_qty = available_qty + 1 "
                "WHERE id = ? AND available_qty < total_qty",
                (issue["book_id"],),
            )
            done = True

    if not done:
        flash("This book has already been returned.", "warning")
    elif fine:
        flash(f"Book returned {overdue_days} day(s) late. Fine: ₹{fine} "
              f"({overdue_days} x ₹{FINE_PER_DAY}).", "warning")
    else:
        flash("Book returned on time. No fine.", "success")
    return back_to_list("issues")


# ---------- Dashboard (analytics) ----------
def last_months(n=6):
    """Return the last n months as 'YYYY-MM', oldest first."""
    y, m = date.today().year, date.today().month
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    return out[::-1]


@app.route("/dashboard")
def dashboard():
    db = get_db()
    today = date.today()
    today_s = today.isoformat()

    b = db.execute(
        "SELECT COUNT(*) AS titles, COALESCE(SUM(total_qty), 0) AS copies, "
        "COALESCE(SUM(available_qty), 0) AS available FROM books"
    ).fetchone()
    total_students = db.execute("SELECT COUNT(*) FROM students").fetchone()[0]
    issued_now = db.execute("SELECT COUNT(*) FROM issues WHERE return_date IS NULL").fetchone()[0]
    returned = db.execute("SELECT COUNT(*) FROM issues WHERE return_date IS NOT NULL").fetchone()[0]
    overdue = db.execute(
        "SELECT COUNT(*) FROM issues WHERE return_date IS NULL AND due_date < ?", (today_s,)
    ).fetchone()[0]
    fine_collected = db.execute(
        "SELECT COALESCE(SUM(fine), 0) FROM issues WHERE return_date IS NOT NULL"
    ).fetchone()[0]

    overdue_rows = db.execute(
        "SELECT due_date FROM issues WHERE return_date IS NULL AND due_date < ?", (today_s,)
    ).fetchall()
    pending_fine = sum(
        (today - date.fromisoformat(r["due_date"])).days * FINE_PER_DAY for r in overdue_rows
    )

    rows = db.execute(
        "SELECT category, COUNT(*) AS c FROM books GROUP BY category ORDER BY c DESC, category"
    ).fetchall()
    cat_labels = [r["category"] for r in rows]
    cat_values = [r["c"] for r in rows]

    months = last_months(6)
    issue_counts = {r["m"]: r["c"] for r in db.execute(
        "SELECT substr(issue_date, 1, 7) AS m, COUNT(*) AS c FROM issues GROUP BY m")}
    return_counts = {r["m"]: r["c"] for r in db.execute(
        "SELECT substr(return_date, 1, 7) AS m, COUNT(*) AS c FROM issues "
        "WHERE return_date IS NOT NULL GROUP BY m")}

    return render_template(
        "dashboard.html",
        section="dashboard",
        total_titles=b["titles"], total_copies=b["copies"], available=b["available"],
        total_students=total_students, issued_now=issued_now, returned=returned,
        overdue=overdue, fine_collected=fine_collected, pending_fine=pending_fine,
        fine_per_day=FINE_PER_DAY,
        cat_labels=cat_labels, cat_values=cat_values,
        month_labels=months,
        month_issues=[issue_counts.get(m, 0) for m in months],
        month_returns=[return_counts.get(m, 0) for m in months],
        availability_values=[b["available"], b["copies"] - b["available"]],
    )


init_db()

if __name__ == "__main__":
    app.run(debug=False)