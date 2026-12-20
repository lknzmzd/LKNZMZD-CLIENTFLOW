"""v0.3 CRM schema, validation, and workspace-scoped operations."""
from datetime import date
from clientflow import clean, cents, STAGES

PRIORITIES = ("Low", "Normal", "High", "Urgent")
CHANNELS = ("Note", "Email", "Call", "Meeting", "Message")
TASK_TYPES = ("Task", "Milestone")
ACTIVE_STAGES = STAGES[:3]

MIGRATION_3 = """
ALTER TABLE clients ADD COLUMN company TEXT NOT NULL DEFAULT '';
ALTER TABLE clients ADD COLUMN email TEXT NOT NULL DEFAULT '';
ALTER TABLE clients ADD COLUMN phone TEXT NOT NULL DEFAULT '';
ALTER TABLE clients ADD COLUMN notes TEXT NOT NULL DEFAULT '';
ALTER TABLE jobs ADD COLUMN due_date TEXT NOT NULL DEFAULT '';
ALTER TABLE jobs ADD COLUMN priority TEXT NOT NULL DEFAULT 'Normal' CHECK(priority IN ('Low','Normal','High','Urgent'));
ALTER TABLE jobs ADD COLUMN notes TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX jobs_scope ON jobs(workspace_id,id);
CREATE TABLE interactions(
 id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 client_id INTEGER NOT NULL, actor_id INTEGER NOT NULL,
 channel TEXT NOT NULL CHECK(channel IN ('Note','Email','Call','Meeting','Message')),
 occurred_on TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 FOREIGN KEY(workspace_id,client_id) REFERENCES clients(workspace_id,id),
 FOREIGN KEY(workspace_id,actor_id) REFERENCES users(workspace_id,id)
);
CREATE INDEX interactions_scope ON interactions(workspace_id,client_id,id);
CREATE TABLE tasks(
 id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
 job_id INTEGER NOT NULL, title TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('Task','Milestone')),
 due_date TEXT NOT NULL DEFAULT '', completed INTEGER NOT NULL DEFAULT 0 CHECK(completed IN (0,1)),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 FOREIGN KEY(workspace_id,job_id) REFERENCES jobs(workspace_id,id)
);
CREATE INDEX tasks_scope ON tasks(workspace_id,job_id,id);
PRAGMA user_version=3;
"""

def identifier(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Invalid record ID.")

def optional_date(value, required=False):
    if not value and not required:
        return ""
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError()
    except (ValueError,TypeError):
        raise ValueError("Use a valid date (YYYY-MM-DD).") from None
    return value

def choose(value, choices, label):
    if value not in choices:
        raise ValueError("Invalid " + label + ".")
    return value

def client_details(name, contact="", company="", email="", phone="", notes=""):
    return (clean(name,"Client name",120), clean(contact,"Contact",200,False),
            clean(company,"Company",120,False), clean(email,"Email",254,False),
            clean(phone,"Phone",64,False), clean(notes,"Client notes",1000,False))

def project_details(title, amount, due_date="", priority="Normal", notes=""):
    return (clean(title,"Job title",160), cents(amount), optional_date(due_date),
            choose(priority,PRIORITIES,"priority"), clean(notes,"Project notes",1000,False))

class CRMOperations:
    def edit_client(self, token, cid, name, contact="", company="", email="", phone="", notes=""):
        identifier(cid)
        values = client_details(name,contact,company,email,phone,notes)
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            result = db.execute("""UPDATE clients SET name=?, contact=?, company=?, email=?, phone=?, notes=?
                WHERE workspace_id=? AND id=?""",(*values,user["workspace_id"],cid))
            if result.rowcount != 1:
                raise ValueError("Unknown client.")
            self.audit(db,user,"client_edited",cid)

    def edit_job(self, token, jid, title, amount, due_date="", priority="Normal", notes=""):
        identifier(jid)
        values = project_details(title,amount,due_date,priority,notes)
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            result = db.execute("""UPDATE jobs SET title=?,amount=?,due_date=?,priority=?,notes=?
                WHERE workspace_id=? AND id=?""",(*values,user["workspace_id"],jid))
            if result.rowcount != 1:
                raise ValueError("Unknown job.")
            self.audit(db,user,"job_edited",jid)

    def add_interaction(self, token, cid, channel, occurred_on, body):
        identifier(cid)
        channel = choose(channel,CHANNELS,"interaction channel")
        occurred_on = optional_date(occurred_on,required=True)
        body = clean(body,"Interaction",1000)
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            wid = user["workspace_id"]
            if not db.execute("SELECT 1 FROM clients WHERE workspace_id=? AND id=?",(wid,cid)).fetchone():
                raise ValueError("Unknown client.")
            iid = db.execute("""INSERT INTO interactions(workspace_id,client_id,actor_id,channel,occurred_on,body)
                VALUES(?,?,?,?,?,?)""",(wid,cid,user["id"],channel,occurred_on,body)).lastrowid
            self.audit(db,user,"interaction_added",iid)
            return iid

    def add_task(self, token, jid, title, kind="Task", due_date=""):
        identifier(jid)
        title = clean(title,"Task title",160)
        kind = choose(kind,TASK_TYPES,"task type")
        due_date = optional_date(due_date)
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            wid = user["workspace_id"]
            if not db.execute("SELECT 1 FROM jobs WHERE workspace_id=? AND id=?",(wid,jid)).fetchone():
                raise ValueError("Unknown job.")
            tid = db.execute("""INSERT INTO tasks(workspace_id,job_id,title,kind,due_date)
                VALUES(?,?,?,?,?)""",(wid,jid,title,kind,due_date)).lastrowid
            self.audit(db,user,"task_added",tid)
            return tid

    def set_task_completed(self, token, tid, completed):
        identifier(tid)
        if completed not in (0,1):
            raise ValueError("Invalid task status.")
        with self.tx() as db:
            user = self.actor(db,token,write=True)
            wid = user["workspace_id"]
            row = db.execute("SELECT completed FROM tasks WHERE workspace_id=? AND id=?",(wid,tid)).fetchone()
            if row is None:
                raise ValueError("Unknown task.")
            if row["completed"] != completed:
                db.execute("UPDATE tasks SET completed=? WHERE workspace_id=? AND id=?",(completed,wid,tid))
                self.audit(db,user,"task_completed" if completed else "task_reopened",tid)

def overdue(job, today):
    return job["stage"] in ACTIVE_STAGES and bool(job.get("due_date")) and job["due_date"] < today

def filter_jobs(jobs, q="", stage="", priority="", due="", sort="newest", today=None):
    today = today or date.today().isoformat()
    query = q.strip().casefold()
    rows = [j for j in jobs if
            (not query or any(query in str(j.get(k,"")).casefold() for k in ("title","client_name","notes","client_search"))) and
            (not stage or j["stage"] == stage) and
            (not priority or j.get("priority","Normal") == priority) and
            (not due or (overdue(j,today) if due == "overdue" else
                j["stage"] in ACTIVE_STAGES and j.get("due_date") == today))]
    if sort == "deadline":
        return sorted(rows,key=lambda j:(not j.get("due_date"),j.get("due_date",""),-j["id"]))
    if sort == "priority":
        return sorted(rows,key=lambda j:(-PRIORITIES.index(j.get("priority","Normal")),-j["id"]))
    if sort == "title":
        return sorted(rows,key=lambda j:(j["title"].casefold(),j["id"]))
    return sorted(rows,key=lambda j:-j["id"])
