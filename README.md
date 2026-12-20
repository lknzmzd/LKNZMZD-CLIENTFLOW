# LKNZMZD ClientFlow

Client and work management for independent service businesses.

## v0.3.0 — CRM and project management

ClientFlow supports separate business workspaces, username/password sign-in, owner/editor/viewer permissions, activity history and local backup/restore. v0.3 adds editable client profiles, client interaction history, a five-column Kanban pipeline, project notes, deadline and priority tracking, task/milestone completion and search. This remains an experimental loopback-only project, **not an Internet-ready CRM**. Use fictional data only.

### Quick start (Python 3.11+)

No third-party packages are required.

```powershell
git pull
python app.py create-workspace "My Business" myowner
python app.py
```

Enter a unique password when prompted (12–128 characters; never include it in a command or commit). Open http://127.0.0.1:8765 and sign in. The owner can create editor and viewer accounts from the dashboard. Each account belongs to exactly one workspace; login determines workspace membership on the server. Create other workspaces with the same CLI command and a different globally unique username.

### Upgrading from v0.2

Stop the old application and make a backup before updating. For example, from the existing repository:

```powershell
python app.py backup backups/pre-v03.sqlite3
git pull
python app.py
```

The existing default filename remains `data/clientflow-v2.sqlite3` deliberately. Its internal SQLite schema upgrades from version 2 to 3 in one transaction on first open. Existing users, sessions, clients, jobs, amounts, statuses, IDs and activity records are preserved; new profile fields start empty, project priority starts Normal, and interaction/task lists start empty. If a migration cannot complete, SQLite rolls it back. Restore an older backup to a separate file before using it; it will upgrade on open. Do not start v0.2 against a migrated v0.3 database.

### Using the CRM

- **Client directory:** create or edit a client's name, company, reference/contact, email, phone and notes. Record dated calls, meetings, emails, messages and notes; history is attributed to the signed-in user and sorted newest first by interaction date.
- **Project pipeline:** five stages (Inquiry, Quoted, In progress, Completed, Cancelled), move a project with its status dropdown, update its estimated amount/payment, title, notes, deadline and priority. No drag-and-drop or separate accounting ledger is implied.
- **Tasks and milestones:** add project-specific tasks/milestones with optional deadlines; mark complete, reopen, and see completion progress. Project notes are editable; interactions are append-only and tasks are not deleted in this version.
- **Search and filters:** case-insensitive search over client profiles and project titles/notes; filter the pipeline by stage, priority, overdue/due today and order by newest, deadline, priority or title. Search narrows the directory too; project-specific filters otherwise affect only the pipeline. Totals reflect all workspace data, not just the filtered cards.
- **Deadline indicators:** date-only (server's local calendar date); overdue/due-today counts exclude completed and cancelled projects. Overdue task count covers incomplete dated tasks in active projects. Tasks do not automatically change project status.
- The UI is server-rendered, without external assets or JavaScript; narrow screens can scroll the Kanban lanes horizontally.

### Permissions

| Capability | Owner | Editor | Viewer |
|---|---|---|---|
| Read workspace clients and jobs | Yes | Yes | Yes |
| Add/edit clients and jobs, update status | Yes | Yes | No |
| Record interactions, create/complete tasks | Yes | Yes | No |
| Add/disable accounts | Yes | No | No |
| View workspace activity history | Yes | No | No |
| Change own password | Yes | Yes | Yes |

Only a trusted OS operator may provision a new workspace, reset an account password, import or back up / restore data. Owner accounts cannot be disabled in the web interface. Members should change their initial password after the owner shares it privately. Disabling a member or changing/resetting a password revokes their sessions.

### Existing v0.1 data

The original database `data/clientflow.sqlite3` is never modified by v0.2 or v0.3. The current default path is `data/clientflow-v2.sqlite3`. Stop the application before migration, retain a private copy of the old database, create an owner, and explicitly import into that owner's empty workspace:

```powershell
python app.py create-workspace "Imported Business" importedowner
python app.py import-legacy data/clientflow.sqlite3 importedowner
```

The importer preserves amounts, statuses, creation dates and client/job relationships, assigning new internal IDs. It refuses an already populated or previously imported destination. Review client and job counts after import. A trusted operator decides ownership; no automated association with existing customer data occurs.

### Backup and recovery

Stop the app before administrative operations. Keep backups private: they contain business records and password hashes. SQLite backup creates a consistent copy with active sessions removed. Existing destination files are never overwritten.

```powershell
python app.py backup backups/clientflow-v2.sqlite3
python app.py --db data/recovered.sqlite3 restore backups/clientflow-v2.sqlite3
python app.py --db data/recovered.sqlite3
```

The recovered app requires new sign-ins. Inspect the recovered records before replacing the original database. The optional global `--db` flag must appear before the command. Do not copy data files while the app is running or commit database/backup files to Git.

Forgotten password (trusted local OS operator only):

```powershell
python app.py reset-password myowner
```

### Testing and security scope

```powershell
python -m unittest discover -s tests -v
```

Optional real-browser smoke test (requires Playwright and a working Chromium browser): `python tests/browser_smoke.py`. Set `CHROMIUM_PATH` to an installed executable, or install Playwright's Chromium. The standard test suite does not require either.

Tests cover v0.2 transactional migration/rollback, CRM filtering, deadline calculation, client/project edits, interaction/task isolation, task completion/reopening, and isolation, cross-workspace foreign keys, owner/editor/viewer authorization, forged IDs, HTTP host/origin/CSRF checks, session expiry/logout/revocation, password hashing/recovery, XSS escaping, throttling, audit consistency, migration and restoration. Bulk test fixtures reduce KDF cost; a separate test exercises the production hash. Python's standard-library HTTP server binds only to 127.0.0.1. The local application uses salted PBKDF2-HMAC-SHA256 (600,000 iterations), opaque session tokens stored as digests, eight-hour expiry, same-origin POST checks and per-session CSRF tokens, an HttpOnly/SameSite=Strict cookie, and an in-process global throttle of five failed sign-ins per minute. Restored snapshots require fresh sign-in.

The OS operator and local filesystem are trusted; SQLite is not encrypted, HTTP is loopback-only, and cookies are not Secure because HTTPS is not used. The audit trail is transactional but not tamper-proof; OS-level reset events identify the affected account, not the operator's OS identity. No MFA, email verification, invitations, public registration, hosted tenancy, password-hash upgrade strategy, account recovery service, hardened persistent throttling, certified data protection, or independent penetration test. Never expose this server through a tunnel/reverse proxy, and never enter real customer information.

Security references: [OWASP password storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html), [session management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html), [CSRF prevention](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).

### Roadmap

- v0.1: local client and job workflow
- v0.2: authenticated local workspaces, permissions, audit and data recovery
- v0.3: client/project search, editing, deadlines, notes, Kanban, interactions and tasks (implemented)
- v0.4: quotation/invoice documents, jurisdiction-specific requirements, due dates and payment reconciliation
- v0.5: appointments and consent-aware reminders
- Before a hosted pilot: supported framework, HTTPS, durable throttling, robust identity/recovery, privacy/retention controls, independent authorization review, production monitoring and deployment hardening.

Pricing hypothesis: EUR 9.99–29.99/month; validate with actual service businesses before developing paid tiers.

