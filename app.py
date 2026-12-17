"""Loopback-only prototype. Not a production web server."""
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from secrets import token_urlsafe, compare_digest
from urllib.parse import parse_qs, urlsplit
from clientflow import Store, STAGES, PAYMENTS, money, metrics

HOST, PORT = "127.0.0.1", 8765
ORIGIN = f"http://{HOST}:{PORT}"
TOKEN = token_urlsafe(32)

def esc(value):
    return escape(str(value), quote=True)

def options(values, selected=""):
    return "".join(f'<option{" selected" if v == selected else ""}>{esc(v)}</option>' for v in values)

def form(action, fields, label):
    return f'<form method="post" action="{action}"><input type="hidden" name="csrf" value="{TOKEN}">{fields}<button>{label}</button></form>'

def dashboard(store, error=""):
    clients, jobs = store.snapshot()
    m = metrics(clients, jobs)
    cards = "".join(f'<article><small>{label}</small><strong>{value}</strong></article>'
                    for label,value in [("Clients",m["clients"]),("Active jobs",m["active"]),
                    ("Unpaid quoted work",money(m["unpaid"])),("Marked paid",money(m["paid"]))])
    client_options = "".join(f'<option value="{c["id"]}">{esc(c["name"])}</option>' for c in clients)
    client_form = form("/clients", '<label>Client name<input name="name" required maxlength="120"></label><label>Contact (optional)<input name="contact" maxlength="200"></label>', "Add client")
    job_form = form("/jobs", f'<label>Client<select name="client_id" required>{client_options}</select></label><label>Job title<input name="title" required maxlength="160"></label><label>Amount (EUR)<input name="amount" type="number" min="0" max="99999999.99" step="0.01" value="0" required></label>', "Add job") if clients else '<p>Add a client to begin.</p>'
    rows = []
    for job in jobs:
        fields = f'<input type="hidden" name="id" value="{job["id"]}"><label>Stage<select name="stage">{options(STAGES,job["stage"])}</select></label><label>Payment<select name="payment">{options(PAYMENTS,job["payment"])}</select></label>'
        rows.append(f'<tr><td>{esc(job["title"])}</td><td>{esc(job["client_name"])}</td><td>{money(job["amount"])}</td><td>{form("/update",fields,"Save")}</td></tr>')
    directory = "".join(f'<li><b>{esc(c["name"])}</b> {esc(c["contact"])}</li>' for c in clients) or "<li>No clients yet.</li>"
    error_html = f'<p role="alert" class="warning">{esc(error)}</p>' if error else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1"><title>ClientFlow</title>
    <style>
    *{{box-sizing:border-box}}body{{margin:0;background:#101722;color:#e5edf6;font:15px system-ui}}
    header{{border-bottom:1px solid #293647;padding:20px 5%;font-weight:700;letter-spacing:1px}}
    main{{max-width:1180px;margin:auto;padding:28px 20px}}h1{{font-size:30px;margin:0}}h2{{font-size:19px}}
    small,p{{color:#a7b5c7}}.cards,.forms{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px;margin:22px 0}}
    article,section{{background:#182230;border:1px solid #293647;border-radius:12px;padding:18px}}
    article strong{{display:block;font-size:26px;margin-top:8px}}label{{display:block;font-size:13px;margin:10px 0}}
    input,select,button{{font:inherit;border:1px solid #41536a;border-radius:6px;padding:9px;color:#e5edf6;background:#101722}}
    input,select{{display:block;width:100%;margin-top:5px}}button{{background:#226bdb;border-color:#226bdb;cursor:pointer}}
    table{{width:100%;border-collapse:collapse;text-align:left}}td,th{{padding:12px;border-bottom:1px solid #293647}}
    td form{{display:flex;align-items:end;gap:8px;flex-wrap:wrap}}td label{{margin:0}}.scroll{{overflow-x:auto}}
    .warning{{color:#ffd39e}}li{{padding:7px}}footer{{color:#a7b5c7;margin:20px 0}}
    </style></head><body><header>LKNZMZD / CLIENTFLOW</header><main>
    <h1>Business overview</h1><p>Local prototype · EUR · fictional data only</p>{error_html}
    <div class="cards">{cards}</div><div class="forms"><section><h2>New client</h2>{client_form}</section>
    <section><h2>New job</h2>{job_form}</section><section><h2>Client directory</h2><ul>{directory}</ul></section></div>
    <section class="scroll"><h2>Job pipeline</h2><table><thead><tr><th>Job</th><th>Client</th><th>Amount</th><th>Status</th></tr></thead>
    <tbody>{''.join(rows) or '<tr><td colspan="4">No jobs yet.</td></tr>'}</tbody></table></section>
    <footer>Amounts are manually entered estimates, not invoices or verified revenue. v0.1.0</footer></main></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def send_page(self, status, body):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get("Host") == f"{HOST}:{PORT}"

    def do_GET(self):
        if not self.valid_host():
            self.send_page(403,"Forbidden")
        elif urlsplit(self.path).path == "/":
            self.send_page(200,dashboard(self.server.store))
        else:
            self.send_page(404,"Not found")

    def do_POST(self):
        if not self.valid_host() or self.headers.get("Origin", ORIGIN) != ORIGIN:
            self.send_page(403,"Forbidden")
            return
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.send_page(415,"Unsupported content type")
            return
        try:
            length = int(self.headers.get("Content-Length","0"))
            if not 0 < length <= 8192:
                raise ValueError("Invalid request length")
            fields = parse_qs(self.rfile.read(length).decode("utf-8"),keep_blank_values=True,max_num_fields=12)
            if any(len(v)!=1 for v in fields.values()):
                raise ValueError("Duplicate field")
            f = {k:v[0] for k,v in fields.items()}
            if not compare_digest(f.get("csrf","").encode("utf-8"),TOKEN.encode("ascii")):
                self.send_page(403,"Forbidden")
                return
            store = self.server.store
            if self.path == "/clients":
                store.add_client(f["name"],f.get("contact",""))
            elif self.path == "/jobs":
                store.add_job(int(f["client_id"]),f["title"],f["amount"])
            elif self.path == "/update":
                store.update_job(int(f["id"]),f["stage"],f["payment"])
            else:
                self.send_page(404,"Not found")
                return
        except (ValueError, KeyError) as exc:
            self.send_page(400,dashboard(self.server.store,str(exc)))
            return
        self.send_response(303)
        self.send_header("Location","/")
        self.end_headers()

def main():
    store = Store(Path(__file__).resolve().parent / "data" / "clientflow.sqlite3")
    with HTTPServer((HOST,PORT), Handler) as server:
        server.store = store
        print(f"ClientFlow: {ORIGIN}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__ == "__main__":
    main()
