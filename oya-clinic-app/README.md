# OYA Clinic MOA PIN Payroll App

This is a separate, independent Flask/SQLite application for OYA Clinic.

## Staff
- Furton
- Reem
- Nadeen

## First-run PINs
- MOA default PIN: `1111`
- Admin PIN: `9002`

Change PINs before real use.

## Run on Mac

```bash
cd oya-clinic-app
python3 -m pip install -r requirements.txt
python3 app.py
```

Open:

```text
http://127.0.0.1:5056
```

## Data safety

- Data saves to `data/oya-clinic.sqlite3`.
- PINs are saved as hashed PINs, not plain text.
- Every check-in is saved immediately.
- Every check-out is saved immediately.
- Every staff note is saved immediately.
- Every check-in, check-out, and note is recorded in the event log.
- Admin shift edits are recorded in the correction audit log.
- Shifts are voided rather than silently deleted.
- Paid payroll cycles lock included shifts.
- Download a database backup from the admin page before every payroll run.

## Payroll cycle

Completed unpaid shifts accumulate until admin clicks `Mark Paid / Start New Cycle`.
Those shifts are locked into a payment cycle. New completed shifts become part of the next cycle.
