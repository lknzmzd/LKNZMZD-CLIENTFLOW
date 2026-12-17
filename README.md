# LKNZMZD ClientFlow

Client and work management for independent service businesses.

## v0.1.0 — local prototype

The first milestone is a single-operator, local-only workflow: client records, job tracking, quotation amounts and payment status. This is not a hosted CRM or an accounting/invoicing product. Use fictional data only until authentication, tenant isolation, privacy controls and backup/restore have been verified.

## Run

Python 3.11+; no third-party dependencies.

```sh
python app.py
```

Open http://127.0.0.1:8765. The SQLite database is stored in the ignored `data/` directory. Run tests with `python -m unittest discover -s tests -v`.

## Roadmap

- v0.1: local client and job workflow
- v0.2: authentication, tenant boundaries, authorization tests, migrations, audit trail and backup/restore
- v0.3: quotation and invoice documents, jurisdiction-specific requirements, due dates and payment reconciliation
- v0.4: appointments, consent-aware reminders and customer portal
- v0.5: deployment hardening, localization, billing and pilot users

No real customer records, credentials, database files or generated documents should be committed to this public repository. Do not expose the prototype to the Internet.

Pricing hypothesis: EUR 9.99–29.99/month; validate with actual service businesses before developing paid tiers.
