"""Authenticated local workspace storage. Every business operation is scoped server-side."""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager, closing
from pathlib import Path
from clientflow import STAGES, PAYMENTS, clean
from crm import CRMOperations, MIGRATION_3, identifier, client_details, project_details

VERSION = 3
TTL = 8 * 3600
ROUNDS = 600_000

class Denied(Exception):
    pass

class Unauthenticated(Denied):
    pass

def username(value):
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,63}", value):
        raise ValueError("Username: 3–64 letters, digits, dots, underscores or hyphens.")
    return value

def derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ROUNDS)

def new_password(value):
    if not 12 <= len(value) <= 128:
        raise ValueError("Password must contain 12–128 characters.")
    salt = secrets.token_bytes(16)
    return salt.hex(), derive(value, salt).hex()

def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

def csrf(token):
    return digest("clientflow-csrf:" + token)

SCHEMA = """
CREATE TABLE workspaces(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE users(id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 username TEXT UNIQUE NOT NULL, salt TEXT NOT NULL, password_hash TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('owner','editor','viewer')),
 active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), UNIQUE(workspace_id,id));
CREATE UNIQUE INDEX one_owner ON users(workspace_id) WHERE role='owner';
CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires INTEGER NOT NULL);
CREATE INDEX session_expiry ON sessions(expires);
CREATE TABLE clients(id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 name TEXT NOT NULL, contact TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(workspace_id,id));
CREATE TABLE jobs(id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 client_id INTEGER NOT NULL, title TEXT NOT NULL,
 stage TEXT NOT NULL CHECK(stage IN ('Inquiry','Quoted','In progress','Completed','Cancelled')),
 amount INTEGER NOT NULL CHECK(amount >= 0),
 payment TEXT NOT NULL CHECK(payment IN ('Unpaid','Paid')),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 FOREIGN KEY(workspace_id,client_id) REFERENCES clients(workspace_id,id));
CREATE INDEX jobs_workspace ON jobs(workspace_id,id);
CREATE TABLE audit(id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 actor_id INTEGER NOT NULL, action TEXT NOT NULL, target_id INTEGER,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 FOREIGN KEY(workspace_id,actor_id) REFERENCES users(workspace_id,id));
CREATE INDEX audit_workspace ON audit(workspace_id,id);
CREATE TABLE legacy_imports(workspace_id INTEGER PRIMARY KEY REFERENCES workspaces(id),
 imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
PRAGMA user_version=2;
"""

def private_file(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)

def connect(path, readonly=False):
    path = Path(path).resolve()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) if readonly else sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db

def validate_database(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (2, VERSION):
        raise ValueError("Unsupported database version.")
    expected = {"workspaces","users","sessions","clients","jobs","audit","legacy_imports"}
    if version == 3:
        expected |= {"interactions","tasks"}
        for table, columns in {"clients":{"company","email","phone","notes"},"jobs":{"due_date","priority","notes"}}.items():
            if not columns <= {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                raise ValueError("Incomplete CRM database.")
    actual = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not expected <= actual:
        raise ValueError("Incomplete workspace database.")
    if [r[0] for r in db.execute("PRAGMA integrity_check")] != ["ok"] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Database integrity check failed.")

class WorkspaceStore(CRMOperations):
    def __init__(self, path, clock=time.time):
        self.path, self.clock = Path(path), clock
        try:
            private_file(self.path)
        except FileExistsError:
            pass
        with self.tx() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] == 0 and not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                for part in SCHEMA.split(";"):
                    if part.strip():
                        db.execute(part)
            else:
                validate_database(db)
            if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                for part in MIGRATION_3.split(";"):
                    if part.strip():
                        db.execute(part)
            validate_database(db)

    @contextmanager
    def tx(self, write=True):
        with closing(connect(self.path)) as db:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    @staticmethod
    def audit(db, actor, action, target=None):
        db.execute("INSERT INTO audit(workspace_id,actor_id,action,target_id) VALUES(?,?,?,?)",
                   (actor["workspace_id"], actor["id"], action, target))

    @staticmethod
    def insert_user(db, wid, name, salt, hashed, role):
        try:
            return db.execute("INSERT INTO users(workspace_id,username,salt,password_hash,role) VALUES(?,?,?,?,?)",
                              (wid,name,salt,hashed,role)).lastrowid
        except sqlite3.IntegrityError as exc:
            raise ValueError("Username already exists or role is invalid.") from exc

    def create_workspace(self, name, owner, password):
        """Trusted local operator only; not exposed over HTTP."""
        name, owner = clean(name,"Workspace name",100), username(owner)
        salt, hashed = new_password(password)
        with self.tx() as db:
            wid = db.execute("INSERT INTO workspaces(name) VALUES(?)",(name,)).lastrowid
            uid = self.insert_user(db,wid,owner,salt,hashed,"owner")
            self.audit(db,{"workspace_id":wid,"id":uid},"workspace_created",wid)
        return wid

    def login(self, name, password):
        try:
            name = username(name)
        except ValueError:
            name = ""
        if len(password) > 128:
            raise Unauthenticated("Invalid credentials.")
        with self.tx() as db:
            user = db.execute("SELECT * FROM users WHERE username=?",(name,)).fetchone()
            salt = bytes.fromhex(user["salt"]) if user else bytes(16)
            expected = bytes.fromhex(user["password_hash"]) if user else bytes(32)
            matched = hmac.compare_digest(derive(password,salt),expected)
            if not (matched and user and user["active"]):
                raise Unauthenticated("Invalid credentials.")
            token = secrets.token_urlsafe(32)
            now = int(self.clock())
            db.execute("DELETE FROM sessions WHERE expires<=?",(now,))
            db.execute("INSERT INTO sessions VALUES(?,?,?)",(digest(token),user["id"],now+TTL))
            self.audit(db,user,"login",user["id"])
            return token

    def actor(self, db, token, *, write=False, owner=False):
        if not token or len(token) != 43:
            raise Unauthenticated("Sign in required.")
        user = db.execute("""SELECT u.id,u.workspace_id,u.username,u.role,w.name AS workspace
            FROM sessions s JOIN users u ON u.id=s.user_id JOIN workspaces w ON w.id=u.workspace_id
            WHERE s.token_hash=? AND s.expires>? AND u.active=1""",
            (digest(token),int(self.clock()))).fetchone()
        if user is None:
            raise Unauthenticated("Sign in required.")
        if (owner and user["role"] != "owner") or (write and user["role"] == "viewer"):
            raise Denied("Permission denied.")
        return user

    def logout(self, token):
        with self.tx() as db:
            user = self.actor(db,token)
            db.execute("DELETE FROM sessions WHERE token_hash=?",(digest(token),))
            self.audit(db,user,"logout",user["id"])

    def password_change(self, token, current, replacement):
        if len(current)>128:
            raise Denied("Incorrect current password.")
        with self.tx() as db:
            user = self.actor(db,token)
            stored = db.execute("SELECT salt,password_hash FROM users WHERE id=?",(user["id"],)).fetchone()
            if not hmac.compare_digest(derive(current,bytes.fromhex(stored["salt"])),bytes.fromhex(stored["password_hash"])):
                raise Denied("Incorrect current password.")
            salt, hashed = new_password(replacement)
            db.execute("UPDATE users SET salt=?,password_hash=? WHERE id=?",(salt,hashed,user["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?",(user["id"],))
            self.audit(db,user,"password_changed",user["id"])

    def reset_password(self, name, replacement):
        """Trusted OS operator emergency recovery; invalidate all previous sessions."""
        name = username(name)
        salt, hashed = new_password(replacement)
        with self.tx() as db:
            user = db.execute("SELECT * FROM users WHERE username=? AND active=1",(name,)).fetchone()
            if user is None:
                raise ValueError("Active account not found.")
            db.execute("UPDATE users SET salt=?,password_hash=? WHERE id=?",(salt,hashed,user["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?",(user["id"],))
            # The CLI is an OS-operator action, not an authenticated owner action.
            # Attribute the affected account and explicitly distinguish the event.
            self.audit(db,user,"operator_password_reset",user["id"])

    def add_member(self, token, name, password, role):
        if role not in ("editor","viewer"):
            raise ValueError("Choose editor or viewer.")
        with self.tx() as db:
            user = self.actor(db,token,owner=True)
            name = username(name)
            salt, hashed = new_password(password)
            uid = self.insert_user(db,user["workspace_id"],name,salt,hashed,role)
            self.audit(db,user,"member_created",uid)
            return uid

    def disable_member(self, token, uid):
        identifier(uid)
        with self.tx() as db:
            user = self.actor(db,token,owner=True)
            changed = db.execute("""UPDATE users SET active=0 WHERE id=? AND workspace_id=?
                AND role!='owner' AND active=1""",(uid,user["workspace_id"]))
            if changed.rowcount != 1:
                raise ValueError("Unknown or unavailable member.")
            db.execute("DELETE FROM sessions WHERE user_id=?",(uid,))
            self.audit(db,user,"member_disabled",uid)

    def add_client(self, token, name, contact="", company="", email="", phone="", notes=""):
        values = client_details(name,contact,company,email,phone,notes)
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            cid = db.execute("INSERT INTO clients(workspace_id,name,contact,company,email,phone,notes) VALUES(?,?,?,?,?,?,?)",
                             (user["workspace_id"],*values)).lastrowid
            self.audit(db,user,"client_created",cid)
            return cid

    def add_job(self, token, client_id, title, amount, due_date="", priority="Normal", notes=""):
        identifier(client_id)
        values = project_details(title,amount,due_date,priority,notes)
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            wid = user["workspace_id"]
            if not db.execute("SELECT 1 FROM clients WHERE workspace_id=? AND id=?",(wid,client_id)).fetchone():
                raise ValueError("Unknown client.")
            jid = db.execute("""INSERT INTO jobs(workspace_id,client_id,title,amount,due_date,priority,notes,stage,payment)
                VALUES(?,?,?,?,?,?,?,'Inquiry','Unpaid')""",(wid,client_id,*values)).lastrowid
            self.audit(db,user,"job_created",jid)
            return jid

    def update_job(self, token, job_id, stage, payment):
        identifier(job_id)
        if stage not in STAGES or payment not in PAYMENTS:
            raise ValueError("Invalid stage or payment status.")
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            result = db.execute("UPDATE jobs SET stage=?,payment=? WHERE workspace_id=? AND id=?",
                                (stage,payment,user["workspace_id"],job_id))
            if result.rowcount != 1:
                raise ValueError("Unknown job.")
            self.audit(db,user,"job_updated",job_id)

    def snapshot(self, token, extended=False):
        with self.tx(write=False) as db:
            user = self.actor(db,token)
            wid = user["workspace_id"]
            clients = db.execute("SELECT * FROM clients WHERE workspace_id=? ORDER BY id DESC",(wid,)).fetchall()
            jobs = db.execute("""SELECT j.*,c.name AS client_name FROM jobs j JOIN clients c
                ON c.workspace_id=j.workspace_id AND c.id=j.client_id WHERE j.workspace_id=? ORDER BY j.id DESC""",(wid,)).fetchall()
            members, events = [], []
            if user["role"] == "owner":
                members = db.execute("SELECT id,username,role,active FROM users WHERE workspace_id=? ORDER BY id",(wid,)).fetchall()
                events = db.execute("""SELECT a.created_at,a.action,a.target_id,u.username FROM audit a JOIN users u
                    ON a.workspace_id=u.workspace_id AND a.actor_id=u.id WHERE a.workspace_id=? ORDER BY a.id DESC LIMIT 50""",(wid,)).fetchall()
            if extended:
                interactions = db.execute("""SELECT i.*,u.username FROM interactions i JOIN users u
                    ON u.id=i.actor_id AND u.workspace_id=i.workspace_id
                    WHERE i.workspace_id=? ORDER BY i.occurred_on DESC,i.id DESC""",(wid,)).fetchall()
                tasks = db.execute("SELECT * FROM tasks WHERE workspace_id=? ORDER BY completed,due_date='',due_date,id",(wid,)).fetchall()
                return user, clients, jobs, members, events, interactions, tasks
            return user, clients, jobs, members, events

    def import_legacy(self, source, owner_name):
        """Offline import from unchanged v0.1 database into an empty workspace."""
        owner_name = username(owner_name)
        with closing(connect(source,readonly=True)) as old, self.tx() as db:
            old.execute("BEGIN")
            if old.execute("PRAGMA user_version").fetchone()[0] != 0:
                raise ValueError("Expected v0.1 source.")
            tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables != {"clients","jobs"} or old.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid legacy source.")
            owner = db.execute("SELECT * FROM users WHERE username=? AND role='owner' AND active=1",(owner_name,)).fetchone()
            if not owner:
                raise ValueError("Destination owner not found.")
            wid = owner["workspace_id"]
            if db.execute("SELECT 1 FROM clients WHERE workspace_id=?",(wid,)).fetchone() or db.execute("SELECT 1 FROM legacy_imports WHERE workspace_id=?",(wid,)).fetchone():
                raise ValueError("Destination must be empty and never previously imported.")
            mapping = {}
            for c in old.execute("SELECT * FROM clients ORDER BY id"):
                mapping[c["id"]] = db.execute("INSERT INTO clients(workspace_id,name,contact,created_at) VALUES(?,?,?,?)",
                    (wid,clean(c["name"],"Client",120),clean(c["contact"],"Contact",200,False),c["created_at"])).lastrowid
            count = 0
            for j in old.execute("SELECT * FROM jobs ORDER BY id"):
                if not isinstance(j["amount"],int) or not 0 <= j["amount"] <= 9999999999 or j["client_id"] not in mapping:
                    raise ValueError("Invalid legacy job.")
                db.execute("""INSERT INTO jobs(workspace_id,client_id,title,stage,amount,payment,created_at)
                    VALUES(?,?,?,?,?,?,?)""",(wid,mapping[j["client_id"]],clean(j["title"],"Job",160),j["stage"],j["amount"],j["payment"],j["created_at"]))
                count += 1
            db.execute("INSERT INTO legacy_imports(workspace_id) VALUES(?)",(wid,))
            self.audit(db,owner,"legacy_imported",wid)
            return len(mapping), count

def copy_database(source, destination, restore=False):
    """Trusted local operator: copy a consistent snapshot; never replace an existing file."""
    source, destination = Path(source), Path(destination)
    with closing(connect(source,readonly=True)) as src:
        validate_database(src)
        private_file(destination)
        try:
            with closing(connect(destination)) as dst:
                src.backup(dst)
                validate_database(dst)
                # Never retain active sessions in a portable snapshot.
                with dst:
                    dst.execute("DELETE FROM sessions")
                validate_database(dst)
        except BaseException:
            destination.unlink()
            raise

