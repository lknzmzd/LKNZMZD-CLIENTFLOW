"""Local ClientFlow persistence and validation."""
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

STAGES = ("Inquiry", "Quoted", "In progress", "Completed", "Cancelled")
PAYMENTS = ("Unpaid", "Paid")

def clean(value, label, limit, required=True):
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise ValueError(f"{label}: expected {'1' if required else '0'}–{limit} characters")
    return value

def cents(value):
    value = value.strip()
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Amount must be a nonnegative EUR amount with at most two decimals")
    whole, _, fraction = value.partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))

def money(value):
    return f"€{value // 100:,}.{value % 100:02d}"

class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS clients (
              id INTEGER PRIMARY KEY, name TEXT NOT NULL, contact TEXT NOT NULL,
              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS jobs (
              id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL REFERENCES clients(id),
              title TEXT NOT NULL, stage TEXT NOT NULL CHECK(stage IN
                ('Inquiry','Quoted','In progress','Completed','Cancelled')),
              amount INTEGER NOT NULL CHECK(amount >= 0),
              payment TEXT NOT NULL CHECK(payment IN ('Unpaid','Paid')),
              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def add_client(self, name, contact=""):
        name = clean(name, "Client name", 120)
        contact = clean(contact, "Contact", 200, False)
        with self.connection() as db:
            return db.execute("INSERT INTO clients(name,contact) VALUES(?,?)",
                              (name, contact)).lastrowid

    def add_job(self, client_id, title, amount):
        title = clean(title, "Job title", 160)
        amount = cents(amount)
        with self.connection() as db:
            if not db.execute("SELECT id FROM clients WHERE id=?", (client_id,)).fetchone():
                raise ValueError("Unknown client")
            return db.execute(
                "INSERT INTO jobs(client_id,title,stage,amount,payment) VALUES(?,?,'Inquiry',?,'Unpaid')",
                (client_id,title,amount)).lastrowid

    def update_job(self, job_id, stage, payment):
        if stage not in STAGES or payment not in PAYMENTS:
            raise ValueError("Invalid stage or payment status")
        with self.connection() as db:
            result = db.execute("UPDATE jobs SET stage=?,payment=? WHERE id=?",
                                (stage,payment,job_id))
            if result.rowcount != 1:
                raise ValueError("Unknown job")

    def snapshot(self):
        with self.connection() as db:
            db.execute("BEGIN")
            clients = db.execute("SELECT * FROM clients ORDER BY id DESC").fetchall()
            jobs = db.execute("""SELECT jobs.*, clients.name AS client_name FROM jobs
                                 JOIN clients ON clients.id=jobs.client_id ORDER BY jobs.id DESC""").fetchall()
        return clients, jobs

def metrics(clients, jobs):
    active = [j for j in jobs if j["stage"] not in ("Completed", "Cancelled")]
    quoted = [j for j in jobs if j["stage"] in ("Quoted", "In progress", "Completed")]
    return {"clients": len(clients), "active": len(active),
            "unpaid": sum(j["amount"] for j in quoted if j["payment"] == "Unpaid"),
            "paid": sum(j["amount"] for j in jobs if j["payment"] == "Paid")}
