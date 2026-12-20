import math
import re
import sqlite3
from datetime import date, datetime, timedelta

from flask import Flask, flash, redirect, render_template, request, url_for

app = Flask(__name__)
app.secret_key = "library-secret-key-change-me"

DB = "db.sqlite"
PER_PAGE = 5          # rows per page
LOAN_DAYS = 14        # standard borrowing period
FINE_PER_DAY = 5      # Rs. 5 per overdue day

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z .'-]{1,49}$")
AUTHOR_RE = re.compile(r"^[A-Za-z][A-Za-z .,'&-]{1,99}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^[6-9]\d{9}$")            # 10-digit Indian mobile
ISBN_RE = re.compile(r"^(\d{9}[\dX]|\d{13})$")    # ISBN-10 or ISBN-13


# ---------------------------------------------------------------- database
def get_db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            publisher TEXT,
            isbn TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL,
            pub_year INTEGER NOT NULL,
            total_qty INTEGER NOT NULL,
            available_qty INTEGER NOT NULL,
            price REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'Available'
        );
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            department TEXT NOT NULL,
            semester TEXT NOT NULL,
            address TEXT,
            reg_date TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS issues (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            issue_date TEXT NOT NULL,
            due_date TEXT NOT NULL,
            return_date TEXT,
            status TEXT NOT NULL DEFAULT 'Issued',
            fine_amount REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
            FOREIGN KEY (book_id) REFERENCES books(id) ON DELETE CASCADE
        );
        """
    )
    empty = (
        conn.execute("SELECT COUNT(*) FROM books").fetchone()[0] == 0
        and conn.execute("SELECT COUNT(*) FROM students").fetchone()[0] == 0
    )
    if empty:
        seed_data(conn)
    conn.commit()
    conn.close()


def seed_data(conn):
    """Sample records for testing (inserted only when the database is empty)."""
    def d(days_ago):
        return (date.today() - timedelta(days=days_ago)).isoformat()

    books = [
        # title, author, publisher, isbn, category, year, qty, price
        ("Let Us C", "Yashavant Kanetkar", "BPB Publications", "9788183331630", "Programming", 2008, 5, 350),
        ("Clean Code", "Robert C. Martin", "Pearson", "9780132350884", "Programming", 2008, 3, 599),
        ("Introduction to Algorithms", "Thomas H. Cormen", "MIT Press", "9780262033848", "Computer Science", 2009, 2, 1200),
        ("Wings of Fire", "A. P. J. Abdul Kalam", "Universities Press", "9788173711466", "Biography", 1999, 4, 250),
        ("Database System Concepts", "Abraham Silberschatz", "McGraw Hill", "9780073523323", "Computer Science", 2010, 3, 850),
        ("The Discovery of India", "Jawaharlal Nehru", "Penguin", "9780143031031", "History", 2004, 2, 399),
        ("Python Crash Course", "Eric Matthes", "No Starch Press", "9781593279288", "Programming", 2019, 4, 799),
        ("Shyamchi Aai", "Sane Guruji", "Mehta Publishing House", "9788177661491", "Literature", 1935, 3, 180),
    ]
    conn.executemany(
        "INSERT INTO books (title, author, publisher, isbn, category, pub_year, "
        "total_qty, available_qty, price, status) VALUES (?,?,?,?,?,?,?,?,?, 'Available')",
        [(*b[:7], b[6], b[7]) for b in books],
    )

    students = [
        ("Rohan Patil", "9876543210", "rohan.patil@example.com", "BCA", "Semester 6", "Pune, Maharashtra", d(120)),
        ("Sneha Deshmukh", "9823456781", "sneha.deshmukh@example.com", "BCA", "Semester 4", "Nashik, Maharashtra", d(100)),
        ("Amit Jadhav", "9765432109", "amit.jadhav@example.com", "Computer Science", "Semester 2", "Satara, Maharashtra", d(90)),
        ("Priya Kulkarni", "9922334455", "priya.kulkarni@example.com", "BBA", "Semester 3", "Kolhapur, Maharashtra", d(80)),
        ("Omkar Shinde", "8888777766", "omkar.shinde@example.com", "BCA", "Semester 6", "Mumbai, Maharashtra", d(60)),
    ]
    conn.executemany(
        "INSERT INTO students (full_name, phone, email, department, semester, address, reg_date) "
        "VALUES (?,?,?,?,?,?,?)",
        students,
    )

    issues = [
        # student, book, issue, due, return, status, fine
        (1, 1, d(20), d(6), None, "Issued", 0),        # overdue
        (2, 2, d(5), d(-9), None, "Issued", 0),        # pending, not overdue
        (3, 4, d(40), d(26), d(30), "Returned", 0),
        (4, 7, d(30), d(16), d(10), "Returned", 30),   # 6 days late
        (1, 5, d(25), d(11), d(8), "Returned", 15),    # 3 days late
        (5, 3, d(70), d(56), d(60), "Returned", 0),
    ]
    conn.executemany(
        "INSERT INTO issues (student_id, book_id, issue_date, due_date, return_date, status, fine_amount) "
        "VALUES (?,?,?,?,?,?,?)",
        issues,
    )
    conn.execute(
        "UPDATE books SET available_qty = total_qty - (SELECT COUNT(*) FROM issues "
        "WHERE issues.book_id = books.id AND issues.status = 'Issued')"
    )
    conn.execute(
        "UPDATE books SET status = CASE WHEN available_qty > 0 THEN 'Available' ELSE 'Out of Stock' END"
    )


# ---------------------------------------------------------------- helpers
def parse_date(value):
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except (ValueError, AttributeError):
        return None


def sync_status(conn, book_id):
    conn.execute(
        "UPDATE books SET status = CASE WHEN available_qty > 0 THEN 'Available' "
        "ELSE 'Out of Stock' END WHERE id = ?",
        (book_id,),
    )


def flash_errors(errors):
    for e in errors:
        flash(e, "danger")


def back(tab):
    return redirect(url_for("index", tab=tab))


def paginate(conn, select, base, where, params, order, page):
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) {base} {clause}", params).fetchone()[0]
    pages = max(math.ceil(total / PER_PAGE), 1)
    page = min(max(page, 1), pages)
    rows = conn.execute(
        f"{select} {base} {clause} {order} LIMIT ? OFFSET ?",
        params + [PER_PAGE, (page - 1) * PER_PAGE],
    ).fetchall()
    return [dict(r) for r in rows], total, pages, page


# ---------------------------------------------------------------- validation
def validate_book(conn, form, book_id=None):
    errors = []
    d = {k: form.get(k, "").strip() for k in
         ("title", "author", "publisher", "isbn", "category", "pub_year", "total_qty", "price")}
    d["isbn"] = d["isbn"].replace("-", "").replace(" ", "").upper()

    if not (2 <= len(d["title"]) <= 150):
        errors.append("Book title must be 2-150 characters.")
    if not AUTHOR_RE.match(d["author"]):
        errors.append("Author name must be 2-100 characters (letters, spaces, . , ' & - only).")
    if len(d["publisher"]) > 100:
        errors.append("Publisher must be at most 100 characters.")
    if not ISBN_RE.match(d["isbn"]):
        errors.append("ISBN must be 10 or 13 digits (hyphens allowed).")
    else:
        dup = conn.execute(
            "SELECT id FROM books WHERE isbn = ? AND id != ?", (d["isbn"], book_id or 0)
        ).fetchone()
        if dup:
            errors.append(f"A book with ISBN {d['isbn']} already exists (Book ID {dup['id']}).")
    if not (2 <= len(d["category"]) <= 50):
        errors.append("Category must be 2-50 characters.")

    try:
        d["pub_year"] = int(d["pub_year"])
        if not (1000 <= d["pub_year"] <= date.today().year):
            errors.append(f"Publication year must be between 1000 and {date.today().year}.")
    except ValueError:
        errors.append("Publication year must be a number.")
    try:
        d["total_qty"] = int(d["total_qty"])
        if not (1 <= d["total_qty"] <= 10000):
            errors.append("Quantity must be between 1 and 10000.")
    except ValueError:
        errors.append("Quantity must be a whole number.")
    try:
        d["price"] = float(d["price"])
        if not (0 <= d["price"] <= 100000):
            errors.append("Price must be between 0 and 100000.")
    except ValueError:
        errors.append("Price must be a number.")
    return errors, d


def validate_student(conn, form, student_id=None):
    errors = []
    d = {k: form.get(k, "").strip() for k in
         ("full_name", "phone", "email", "department", "semester", "address")}
    d["email"] = d["email"].lower()

    if not NAME_RE.match(d["full_name"]):
        errors.append("Name must be 2-50 characters (letters, spaces, . ' - only).")
    if not PHONE_RE.match(d["phone"]):
        errors.append("Phone must be a 10-digit mobile number starting with 6, 7, 8 or 9.")
    if not EMAIL_RE.match(d["email"]):
        errors.append("Enter a valid email address.")
    else:
        dup = conn.execute(
            "SELECT id FROM students WHERE email = ? AND id != ?", (d["email"], student_id or 0)
        ).fetchone()
        if dup:
            errors.append("This email is already registered to another student.")
    if not (2 <= len(d["department"]) <= 50):
        errors.append("Department must be 2-50 characters.")
    if not (1 <= len(d["semester"]) <= 30):
        errors.append("Class / Semester is required (max 30 characters).")
    if len(d["address"]) > 200:
        errors.append("Address must be at most 200 characters.")
    return errors, d


# ---------------------------------------------------------------- main page
@app.route("/")
def index():
    tab = request.args.get("tab", "books")
    if tab not in ("books", "students", "issues"):
        tab = "books"
    q = request.args.get("q", "").strip()
    f = request.args.get("f", "").strip()
    try:
        page = int(request.args.get("page", 1))
    except ValueError:
        page = 1

    today = date.today()
    like = f"%{q}%"
    where, params = [], []
    rows, total, pages = [], 0, 1
    categories, departments, students_list, books_list = [], [], [], []

    conn = get_db()
    try:
        if tab == "books":
            select, base, order = "SELECT *", "FROM books", "ORDER BY id DESC"
            if q:
                where.append("(id = ? OR title LIKE ? OR author LIKE ? OR category LIKE ? OR isbn LIKE ?)")
                params += [q, like, like, like, like]
            if f:
                where.append("category = ?")
                params.append(f)
        elif tab == "students":
            select, base, order = "SELECT *", "FROM students", "ORDER BY id DESC"
            if q:
                where.append("(id = ? OR full_name LIKE ? OR phone LIKE ? OR email LIKE ? OR department LIKE ?)")
                params += [q, like, like, like, like]
            if f:
                where.append("department = ?")
                params.append(f)
        else:
            select = "SELECT i.*, s.full_name, b.title"
            base = ("FROM issues i JOIN students s ON s.id = i.student_id "
                    "JOIN books b ON b.id = i.book_id")
            order = "ORDER BY i.id DESC"
            if q:
                where.append("(i.id = ? OR i.student_id = ? OR i.book_id = ? "
                             "OR s.full_name LIKE ? OR b.title LIKE ?)")
                params += [q, q, q, like, like]
            if f == "Overdue":
                where.append("i.status = 'Issued' AND i.due_date < ?")
                params.append(today.isoformat())
            elif f in ("Issued", "Returned"):
                where.append("i.status = ?")
                params.append(f)

        rows, total, pages, page = paginate(conn, select, base, where, params, order, page)

        if tab == "issues":
            for r in rows:
                r["overdue_days"], r["live_fine"] = 0, 0
                if r["status"] == "Issued":
                    late = (today - parse_date(r["due_date"])).days
                    if late > 0:
                        r["overdue_days"] = late
                        r["live_fine"] = late * FINE_PER_DAY

        categories = [r[0] for r in conn.execute("SELECT DISTINCT category FROM books ORDER BY category")]
        departments = [r[0] for r in conn.execute("SELECT DISTINCT department FROM students ORDER BY department")]
        students_list = [dict(r) for r in conn.execute(
            "SELECT id, full_name FROM students ORDER BY full_name")]
        books_list = [dict(r) for r in conn.execute(
            "SELECT id, title, available_qty FROM books WHERE available_qty > 0 ORDER BY title")]
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
    finally:
        conn.close()

    return render_template(
        "index.html", tab=tab, q=q, f=f, page=page, pages=pages, total=total, rows=rows,
        categories=categories, departments=departments,
        students_list=students_list, books_list=books_list,
        today=today.isoformat(), loan_days=LOAN_DAYS, fine_rate=FINE_PER_DAY,
    )


# ---------------------------------------------------------------- books CRUD
@app.route("/books/add", methods=["POST"])
def add_book():
    conn = get_db()
    try:
        errors, d = validate_book(conn, request.form)
        if errors:
            flash_errors(errors)
            return back("books")
        conn.execute(
            "INSERT INTO books (title, author, publisher, isbn, category, pub_year, "
            "total_qty, available_qty, price, status) VALUES (?,?,?,?,?,?,?,?,?, 'Available')",
            (d["title"], d["author"], d["publisher"], d["isbn"], d["category"],
             d["pub_year"], d["total_qty"], d["total_qty"], d["price"]),
        )
        conn.commit()
        flash(f"Book '{d['title']}' added successfully.", "success")
    except sqlite3.Error as e:
        conn.rollback()
        flash(f"Database error: {e}", "danger")
    finally:
        conn.close()
    return back("books")


@app.route("/books/update/<int:book_id>", methods=["POST"])
def update_book(book_id):
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if row is None:
            flash("Book not found.", "danger")
            return back("books")
        errors, d = validate_book(conn, request.form, book_id)
        issued = row["total_qty"] - row["available_qty"]
        if not errors and d["total_qty"] < issued:
            errors.append(f"Total quantity cannot be less than the {issued} copy/copies currently issued.")
        if errors:
            flash_errors(errors)
            return back("books")
        conn.execute(
            "UPDATE books SET title=?, author=?, publisher=?, isbn=?, category=?, pub_year=?, "
            "total_qty=?, available_qty=?, price=? WHERE id=?",
            (d["title"], d["author"], d["publisher"], d["isbn"], d["category"], d["pub_year"],
             d["total_qty"], d["total_qty"] - issued, d["price"], book_id),
        )
        sync_status(conn, book_id)
        conn.commit()
        flash("Book updated successfully.", "success")
    except sqlite3.Error as e:
        conn.rollback()
        flash(f"Database error: {e}", "danger")
    finally:
        conn.close()
    return back("books")


@app.route("/books/delete/<int:book_id>", methods=["POST"])
def delete_book(book_id):
    conn = get_db()
    try:
        active = conn.execute(
            "SELECT COUNT(*) FROM issues WHERE book_id = ? AND status = 'Issued'", (book_id,)
        ).fetchone()[0]
        if active:
            flash("Cannot delete: this book is currently issued to a student.", "danger")
        else:
            conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
            conn.commit()
            flash("Book deleted.", "warning")
    except sqlite3.Error as e:
        conn.rollback()
        flash(f"Database error: {e}", "danger")
    finally:
        conn.close()
    return back("books")


# ---------------------------------------------------------------- students CRUD
@app.route("/students/add", methods=["POST"])
def add_student():
    conn = get_db()
    try:
        errors, d = validate_student(conn, request.form)
        if errors:
            flash_errors(errors)
            return back("students")
        conn.execute(
            "INSERT INTO students (full_name, phone, email, department, semester, address, reg_date) "
            "VALUES (?,?,?,?,?,?,?)",
            (d["full_name"], d["phone"], d["email"], d["department"], d["semester"],
             d["address"], date.today().isoformat()),
        )
        conn.commit()
        flash(f"Student '{d['full_name']}' registered successfully.", "success")
    except sqlite3.Error as e:
        conn.rollback()
        flash(f"Database error: {e}", "danger")
    finally:
        conn.close()
    return back("students")


@app.route("/students/update/<int:student_id>", methods=["POST"])
def update_student(student_id):
    conn = get_db()
    try:
        if conn.execute("SELECT id FROM students WHERE id = ?", (student_id,)).fetchone() is None:
            flash("Student not found.", "danger")
            return back("students")
        errors, d = validate_student(conn, request.form, student_id)
        if errors:
            flash_errors(errors)
            return back("students")
        conn.execute(
            "UPDATE students SET full_name=?, phone=?, email=?, department=?, semester=?, address=? "
            "WHERE id=?",
            (d["full_name"], d["phone"], d["email"], d["department"], d["semester"],
             d["address"], student_id),
        )
        conn.commit()
        flash("Student updated successfully.", "success")
    except sqlite3.Error as e:
        conn.rollback()
        flash(f"Database error: {e}", "danger")
    finally:
        conn.close()
    return back("students")


@app.route("/students/delete/<int:student_id>", methods=["POST"])
def delete_student(student_id):
    conn = get_db()
    try:
        active = conn.execute(
            "SELECT COUNT(*) FROM issues WHERE student_id = ? AND status = 'Issued'", (student_id,)
        ).fetchone()[0]
        if active:
            flash("Cannot delete: this student still has unreturned books.", "danger")
        else:
            conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
            conn.commit()
            flash("Student deleted.", "warning")
    except sqlite3.Error as e:
        conn.rollback()
        flash(f"Database error: {e}", "danger")
    finally:
        conn.close()
    return back("students")


# ---------------------------------------------------------------- issue / return
@app.route("/issue", methods=["POST"])
def issue_book():
    errors = []
    try:
        student_id = int(request.form.get("student_id", ""))
        book_id = int(request.form.get("book_id", ""))
    except ValueError:
        errors.append("Please select a student and a book.")
        student_id = book_id = None

    issue_d = parse_date(request.form.get("issue_date", ""))
    due_raw = request.form.get("due_date", "").strip()
    due_d = None
    if issue_d is None:
        errors.append("Enter a valid issue date.")
    elif issue_d > date.today():
        errors.append("Issue date cannot be in the future.")
    else:
        if due_raw:
            due_d = parse_date(due_raw)
            if due_d is None:
                errors