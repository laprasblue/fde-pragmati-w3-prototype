# Pragmati TalentFlow: final showcase prototype

One recruiting core for two very different clients. Carbon Bank (bank, PeopleCore HCM) and Silico (offshore engineering, no HCM) run the same screening engine; what differs sits in adapters and tenant settings.

| Flow | Who | What you can see working |
|---|---|---|
| **CV screening** | Both | Reads every page (OCR for scans), scores each CV once, re-sorts from cache at $0, shows the CV line behind every match. The AI never rejects. |
| **Dual approval** | Carbon Bank | Branch Manager and Risk Committee approve in parallel, 48h deadline, Risk signs through a link without an HR seat. Changing the salary after approval freezes the requisition and restarts both approvals. |
| **Blind CV and client review** | Silico | Name, contacts, links and employers removed on the server, scanned again, sent as a 72h Silico-branded link. |
| **Multi-pod lock** | Silico | When one pod takes an engineer to final interview, other pods are blocked without learning which client has them. Placement closes the competing pitches and notifies the Bench ERP. |

**What is simulated:** the AI model, the Bench ERP and sign-on are mocks behind real interfaces. Dollar figures are real call counts multiplied by the price list in the clean data room v2.0, not an invoice. Details in [docs/final/ASSUMPTIONS.md](docs/final/ASSUMPTIONS.md).

## Run

```bash
docker compose up --build        # then open http://localhost:8080
docker compose down -v           # reset between rehearsals (also clears the AI cache)
```

Without Docker, see `scripts/dev.sh`. Switch users with the menu at the top right.

| User | Client | Use it for |
|---|---|---|
| Linh | Silico, EU pod | Screening, blind CV, client link |
| Quan | Silico, US pod | The rival pod in the lock demo |
| Khanh Bui | Carbon Bank | Screening with spend confirmation, Risk Committee link |
| Branch Director D1 | Carbon Bank | Approve, change the salary |
| Thao Vu | Carbon Bank | Sees the confidential VP requisition that others cannot |

Click path for the pitch: [docs/final/DEMO_SCRIPT.md](docs/final/DEMO_SCRIPT.md). How the code maps to the clean data room: [docs/final/DATA_ROOM_V2.md](docs/final/DATA_ROOM_V2.md).

## Check it

```bash
cd backend && pytest -q                 # 51 tests; stop the workers first, they share the queue
python scripts/shared_core.py           # shared-core ratio, counted from this repo
```

## Layout

```
backend/app/core/        screening, OCR, PII removal, cost model      shared
backend/app/ports/       PeopleCore, standalone, Bench ERP, AI model   adapters
backend/app/main.py      API
backend/app/worker.py    screening worker (Redis queue)
backend/app/schema.sql   schema and row-level security
backend/seed/            test data and 76 generated CVs
frontend/src/            React workbench, guest page, telemetry console
```
