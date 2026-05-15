# Two Separate MOA PIN Payroll Applications

Included:
- medicine-place-app
- oya-clinic-app

Each clinic is a separate Flask app with its own SQLite database, PIN accounts, hourly wage settings, live clock, live payment tracking, CSV export, backup, payroll cycles, event log, and correction audit log.

Run Medicine Place:
```bash
cd medicine-place-app
python3 -m pip install -r requirements.txt
python3 app.py
```
Open http://127.0.0.1:5055

Run OYA Clinic:
```bash
cd oya-clinic-app
python3 -m pip install -r requirements.txt
python3 app.py
```
Open http://127.0.0.1:5056

Default MOA PIN for both apps: 1111
Medicine Place admin PIN: 9001
OYA Clinic admin PIN: 9002


## Wage fix in this version

- Staff page now has a big current hourly wage input.
- Saving the wage updates the staff account.
- If the MOA is already checked in, saving the wage also updates the active open shift so live payment changes immediately.
- Admin wage changes do the same for any active open shift.
- Wage update events are recorded in the event log.
