"""ClientFlow v0.2 loopback-only browser application."""
import argparse
import getpass
import re
import sqlite3
import time
from collections import deque
from html import escape
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from secrets import token_urlsafe, compare_digest
from urllib.parse import parse_qs
from clientflow import STAGES, PAYMENTS, money, metrics
from workspaces import WorkspaceStore, Denied, Unauthenticated, csrf, TTL, copy_database

HOST, PORT = "127.0.0.1", 8765
ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "data" / "clientflow-v2.sqlite3"
STYLE = (ROOT / "style.css").read_text(encoding="utf-8")
COOKIE = "clientflow_session"

def esc(value):
    return escape(str(value), quote=True)

def options(values, selected=""):
    return "".join(f'<option{" selected" if v == selected else ""}>{esc(v)}</option>' for v in values)

def form(action, fields, label, token, cls=""):
    return f'<form method="post" action="{action}"><input type="hidden" name="csrf" value="{esc(token)}">{fields}<button class="{cls}">{label}</button></form>'

def field(name, label, kind="text", maxlength=128, extra=""):
    return f'<label>{label}<input name="{name}" type="{kind}" maxlength="{maxlength}" required {extra}></label>'

def page(title, content, header=""):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)} · ClientFlow</title>
    <style>{STYLE}</style></head><body><header>LKNZMZD / CLIENTFLOW {header}</header>
    <main>{content}<footer>v0.2.0 · Local prototype · Fictional data only</footer></main></body></html>"""

def error_html(error):
    return f'<p role="alert" class="warning">{esc(error)}</p>' if error else ""

def login_page(token, error=""):
    fields = field("username","Username",maxlength=64,extra='autocomplete="username"') + field("password","Password","password",extra='autocomplete="current-password"')
    return page("Sign in",f'<section class="account"><h1>Sign in</h1><p>Access your business workspace.</p>{error_html(error)}{form("/login",fields,"Sign in",token)}<p>First time? Ask the local operator to create your workspace or account.</p></section>')

def dashboard(data, token, error=""):
    user, clients, jobs, members, events = data
    m = metrics(clients,jobs)
    cards = "".join(f'<article><small>{label}</small><strong>{value}</strong></article>'
                    for label,value in [("Clients",m["clients"]),("Active jobs",m["active"]),
                    ("Unpaid quoted work",money(m["unpaid"])),("Marked paid",money(m["paid"]))])
    can_write = user["role"] != "viewer"
    directory = "".join(f'<li><b>{esc(c["name"])}</b> {esc(c["contact"])}</li>' for c in clients) or "<li>No clients yet.</li>"
    forms = ""
    if can_write:
        client_options = "".join(f'<option value="{c["id"]}">{esc(c["name"])}</option>' for c in clients)
        client_form = form("/clients",field("name","Client name",maxlength=120)+'<label>Contact (optional)<input name="contact" maxlength="200"></label>',"Add client",token)
        job_form = form("/jobs",f'<label>Client<select name="client_id" required>{client_options}</select></label>'+field("title","Job title",maxlength=160)+'<label>Amount (EUR)<input name="amount" type="number" min="0" max="99999999.99" step="0.01" value="0" required></label>',"Add job",token) if clients else '<p>Add a client to begin.</p>'
        forms = f'<section><h2>New client</h2>{client_form}</section><section><h2>New job</h2>{job_form}</section>'
    rows = []
    for job in jobs:
        status = f'{esc(job["stage"])} · {esc(job["payment"])}'
        if can_write:
            fields = f'<input type="hidden" name="id" value="{job["id"]}"><label>Stage<select name="stage">{options(STAGES,job["stage"])}</select></label><label>Payment<select name="payment">{options(PAYMENTS,job["payment"])}</select></label>'
            status = form("/update",fields,"Save",token)
        rows.append(f'<tr><td>{esc(job["title"])}</td><td>{esc(job["client_name"])}</td><td>{money(job["amount"])}</td><td>{status}</td></tr>')
    team = ""
    if user["role"] == "owner":
        add = form("/members",field("username","Username",maxlength=64,extra='autocomplete="off"')+field("password","Initial password","password",extra='autocomplete="new-password" minlength="12"')+'<label>Role<select name="role"><option>editor</option><option>viewer</option></select></label>',"Create account",token)
        member_rows = []
        for member in members:
            action = ""
            if member["role"] != "owner" and member["active"]:
                action = form("/disable",f'<input type="hidden" name="id" value="{member["id"]}">',"Disable",token,"danger")
            member_rows.append(f'<tr><td>{esc(member["username"])}</td><td>{esc(member["role"])}</td><td>{"Active" if member["active"] else "Disabled"}</td><td>{action}</td></tr>')
        events_html = "".join(f'<tr><td>{esc(e["created_at"])}</td><td>{esc(e["username"])}</td><td>{esc(e["action"])}</td><td>{esc(e["target_id"])}</td></tr>' for e in events)
        team = f'<div class="forms admin"><section><h2>Add team member</h2>{add}</section><section class="scroll"><h2>Team accounts</h2><table><thead><tr><th>Username</th><th>Role</th><th>Status</th><th></th></tr></thead><tbody>{"".join(member_rows)}</tbody></table></section></div><section class="scroll admin"><h2>Activity log · last 50</h2><table><thead><tr><th>UTC</th><th>User</th><th>Action</th><th>Record ID</th></tr></thead><tbody>{events_html}</tbody></table></section>'
    change = form("/password",field("current","Current password","password",extra='autocomplete="current-password"') + field("replacement","New password","password",extra='autocomplete="new-password" minlength="12"'),"Change password and sign out",token)
    header = f'<div class="meta"><span class="tag">{esc(user["username"])} · {esc(user["role"])}</span>{form("/logout","","Sign out",token)}</div>'
    jobs_html = "".join(rows) or '<tr><td colspan="4">No jobs yet.</td></tr>'
    content = f"""<h1 class="workspace">{esc(user["workspace"])}</h1><p>Business overview · EUR {"· read only" if not can_write else ""}</p>{error_html(error)}
    <div class="cards">{cards}</div><div class="forms">{forms}<section><h2>Client directory</h2><ul>{directory}</ul></section></div>
    <section class="scroll"><h2>Job pipeline</h2><table><thead><tr><th>Job</th><th>Client</th><th>Amount</th><th>Status</th></tr></thead><tbody>{jobs_html}</tbody></table></section>
    <p>Amounts are manually entered estimates, not invoices or verified revenue.</p>{team}
    <section class="admin"><details><summary>Account security</summary>{change}</details></section>"""
    return page("Workspace",content,header)

class LocalServer(HTTPServer):
    def __init__(self, address, store):
        super().__init__(address, Handler)
        self.store = store
        self.host_header = f"{HOST}:{self.server_port}"
        self.origin = "http://" + self.host_header
        self.login_csrf = token_urlsafe(32)
        self.failed_logins = deque()

    def limited(self):
        now = time.monotonic()
        while self.failed_logins and self.failed_logins[0] <= now - 60:
            self.failed_logins.popleft()
        return len(self.failed_logins) >= 5

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, fmt, *args):
        # Do not log paths, credentials, cookies or arbitrary request fields.
        pass

    def send_page(self, status, body, cookie=None, location=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        if cookie is not None:
            self.send_header("Set-Cookie",f"{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={TTL if cookie else 0}")
        if location:
            self.send_header("Location",location)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def valid_host(self):
        return self.headers.get_all("Host") == [self.server.host_header]

    def session(self):
        try:
            jar = SimpleCookie(self.headers.get("Cookie",""))
            value = jar[COOKIE].value
            return value if re.fullmatch(r"[A-Za-z0-9_-]{43}",value) else ""
        except (CookieError,KeyError):
            return ""

    def do_GET(self):
        if not self.valid_host():
            self.send_page(403,"Forbidden")
        elif self.path != "/":
            self.send_page(404,"Not found")
        else:
            try:
                token = self.session()
                self.send_page(200,dashboard(self.server.store.snapshot(token),csrf(token)))
            except Unauthenticated:
                self.send_page(200,login_page(self.server.login_csrf),cookie="")
            except sqlite3.Error:
                self.send_page(503,"Database unavailable.")

    def do_POST(self):
        if not self.valid_host() or self.headers.get_all("Origin") != [self.server.origin]:
            self.send_page(403,"Forbidden")
            return
        if self.headers.get_content_type() != "application/x-www-form-urlencoded" or self.headers.get("Transfer-Encoding"):
            self.send_page(415,"Unsupported content type")
            return
        token = self.session()
        login = self.path == "/login"
        routes = {"/login","/logout","/clients","/jobs","/update","/members","/disable","/password"}
        if self.path not in routes:
            self.send_page(404,"Not found")
            return
        try:
            lengths = self.headers.get_all("Content-Length",[])
            if len(lengths) != 1 or not 0 < int(lengths[0]) <= 8192:
                raise ValueError("Invalid request length.")
            fields = parse_qs(self.rfile.read(int(lengths[0])).decode("utf-8"),keep_blank_values=True,max_num_fields=12,errors="strict")
            if any(len(v)!=1 for v in fields.values()):
                raise ValueError("Duplicate field.")
            f = {k:v[0] for k,v in fields.items()}
            expected = self.server.login_csrf if login else csrf(token)
            if (not login and not token) or not compare_digest(f.get("csrf","").encode("utf-8"),expected.encode("ascii")):
                self.send_page(403,"Forbidden")
                return
            store = self.server.store
            if login:
                if self.server.limited():
                    self.send_page(429,login_page(expected,"Too many failed sign-ins. Wait one minute."))
                    return
                try:
                    new = store.login(f["username"],f["password"])
                except Unauthenticated:
                    self.server.failed_logins.append(time.monotonic())
                    self.send_page(401,login_page(expected,"Invalid credentials."))
                    return
                # Rotate any existing browser session.
                if token:
                    try:
                        store.logout(token)
                    except Unauthenticated:
                        pass
                self.send_page(303,"",cookie=new,location="/")
                return
            if self.path == "/logout":
                store.logout(token)
                self.send_page(303,"",cookie="",location="/")
                return
            if self.path == "/password":
                store.password_change(token,f["current"],f["replacement"])
                self.send_page(303,"",cookie="",location="/")
                return
            if self.path == "/clients":
                store.add_client(token,f["name"],f.get("contact",""))
            elif self.path == "/jobs":
                store.add_job(token,int(f["client_id"]),f["title"],f["amount"])
            elif self.path == "/update":
                store.update_job(token,int(f["id"]),f["stage"],f["payment"])
            elif self.path == "/members":
                store.add_member(token,f["username"],f["password"],f["role"])
            elif self.path == "/disable":
                store.disable_member(token,int(f["id"]))
            self.send_page(303,"",location="/")
        except Unauthenticated:
            self.send_page(401,"Sign in required.",cookie="")
        except Denied as exc:
            self.send_page(403,esc(exc))
        except (ValueError, KeyError) as exc:
            # Never render arbitrary keys/values or credentials from malformed requests.
            message = "Invalid or incomplete request." if isinstance(exc,KeyError) else str(exc)
            if login:
                self.send_page(400,login_page(self.server.login_csrf,message))
            else:
                try:
                    self.send_page(400,dashboard(self.server.store.snapshot(token),csrf(token),message))
                except Unauthenticated:
                    self.send_page(401,"Sign in required.",cookie="")
        except sqlite3.Error:
            self.send_page(503,"Database unavailable.")

def main():
    parser = argparse.ArgumentParser(description="ClientFlow local workspace prototype")
    parser.add_argument("--db",type=Path,default=DATABASE)
    commands = parser.add_subparsers(dest="command")
    create = commands.add_parser("create-workspace")
    create.add_argument("name")
    create.add_argument("username")
    reset = commands.add_parser("reset-password")
    reset.add_argument("username")
    migrate = commands.add_parser("import-legacy")
    migrate.add_argument("source",type=Path)
    migrate.add_argument("owner")
    backup = commands.add_parser("backup")
    backup.add_argument("destination",type=Path)
    restore = commands.add_parser("restore")
    restore.add_argument("source",type=Path)
    args = parser.parse_args()
    try:
        if args.command == "backup":
            copy_database(args.db,args.destination)
            print("Backup created.")
            return
        if args.command == "restore":
            copy_database(args.source,args.db,restore=True)
            print("Restored into a new database; sign in again.")
            return
        store = WorkspaceStore(args.db)
        if args.command == "create-workspace":
            password = getpass.getpass("Owner password (minimum 12 characters): ")
            if password != getpass.getpass("Confirm password: "):
                raise ValueError("Passwords do not match.")
            store.create_workspace(args.name,args.username,password)
            print("Workspace created.")
        elif args.command == "reset-password":
            password = getpass.getpass("New password (minimum 12 characters): ")
            if password != getpass.getpass("Confirm password: "):
                raise ValueError("Passwords do not match.")
            store.reset_password(args.username,password)
            print("Password reset; previous sessions revoked.")
        elif args.command == "import-legacy":
            clients,jobs = store.import_legacy(args.source,args.owner)
            print(f"Imported {clients} clients and {jobs} jobs. Source unchanged.")
        else:
            with LocalServer((HOST,PORT),store) as server:
                print(f"ClientFlow: {server.origin}")
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
    except (ValueError,OSError,sqlite3.Error) as exc:
        parser.exit(1,f"Error: {exc}\n")

if __name__ == "__main__":
    main()
