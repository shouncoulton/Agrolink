# AgroLink — Complete Project Setup & Handover Guide

This guide walks you step-by-step from **backing up your current database** to **creating a brand-new GitHub repository on your friend's account** and **running AgroLink with all existing data** on your friend's Windows laptop (ideal for guiding them over Google Meet screen-sharing).

---

## 0. Prerequisites (Install on Your Friend's Laptop First)

Ask your friend to install these tools before the call:

1. **Python 3.11 or 3.12** — https://www.python.org/downloads/  
   - **Important:** Tick **"Add python.exe to PATH"** at the bottom of the installer.
2. **PostgreSQL (16, 17, or 18)** — https://www.postgresql.org/download/windows/  
   - Keep the default port `5432`.
   - Remember the `postgres` superuser password set during installation.
   - Leave **pgAdmin 4** and **Command Line Tools (`psql`)** checked.
3. **Git for Windows** — https://git-scm.com/download/win  
   - Use the default options during installation.
4. **VS Code** (Recommended) — https://code.visualstudio.com/
5. **GitHub Account** — Your friend must be logged in to https://github.com in their browser.

### Quick Check (Run in PowerShell on Friend's Laptop)
```powershell
python --version
git --version
Get-Service postgresql*
```
All three should respond without errors, and the PostgreSQL service status should be `Running`.

---

## 1. On YOUR Laptop — Export Full Database Backup & Zip the Project

### Step 1.1: Create a Fresh Full Database Backup
Open PowerShell inside your `AgroLink` folder and run:
```powershell
& "C:\Program Files\PostgreSQL\18\bin\pg_dump.exe" `
  -U agrolink_db_user `
  -d agrolink_db `
  --clean --if-exists --no-owner --no-privileges `
  -f agrolink_database_backup_file.sql
```
- Enter your database password (`agrolink_db_user_password` if using default) when prompted.
- This exports **all tables and all data** (every farmer, buyer, admin account, crops, products, orders, payments, wallet transactions, prices, settings, and logs) into `agrolink_database_backup_file.sql`.

### Step 1.2: Package the Project for Transfer
Copy your `AgroLink` folder to a temporary location (e.g., Desktop) and **clean it before zipping**:

- **MUST INCLUDE:**
  - All source code (`app.py`, `config.py`, `extensions.py`, `models.py`, `requirements.txt`, `.env.example`, `.gitignore`, `blueprints/`, `services/`, `utils/`, `migrations/`, `templates/`, `static/`, `tests/`)
  - `agrolink_database_backup_file.sql` (your fresh full database backup)
  - `static/uploads/` (uploaded product and profile images)
- **MUST DELETE FROM THE COPY BEFORE ZIPPING:**
  - `venv/` (too large; your friend will recreate it)
  - `.git/` (so your friend starts fresh on their own GitHub repo)
  - `__pycache__/` folders
  - `backup/` folder
  - `.env` (**never share your private `.env` secrets/API keys**)

Right-click the cleaned folder → **Compress to ZIP file** (`AgroLink.zip`) and send it to your friend (Google Drive, OneDrive, Telegram, or USB).

---

## 2. On YOUR FRIEND'S Laptop — Extract & Push to Friend's New GitHub Repo

### Step 2.1: Extract the ZIP
1. Extract `AgroLink.zip` to a clean path, e.g.:
   ```text
   C:\Projects\AgroLink
   ```
2. Open that folder in **VS Code** (or open PowerShell inside `C:\Projects\AgroLink`).

### Step 2.2: Create a New Empty Repository on Friend's GitHub
1. On your friend's GitHub account, click **+** (top right) → **New repository**.
2. Repository name: `AgroLink` (choose Public or Private).
3. **Do NOT** check *"Add a README"*, *"Add .gitignore"*, or *"Choose a license"* (keep it completely empty).
4. Click **Create repository** and copy the repository HTTPS URL, e.g.:
   ```text
   https://github.com/<friend-username>/AgroLink.git
   ```

### Step 2.3: Initialize Git & Push the Code
In PowerShell inside `C:\Projects\AgroLink`, run:
```powershell
git init
git branch -M main
git add .
git commit -m "Initial commit: AgroLink project"
git remote add origin https://github.com/<friend-username>/AgroLink.git
git push -u origin main
```
*(If Git asks for identity the first time, run `git config --global user.name "Friend Name"` and `git config --global user.email "friend@email.com"`, then re-run `git commit`.)*

> **Note:** Because `.gitignore` already ignores `.env`, `venv/`, `agrolink_database_backup_file.sql`, and `static/uploads/`, only clean source code is pushed to GitHub — no secrets or large backup files are uploaded.

---

## 3. On YOUR FRIEND'S Laptop — Set Up PostgreSQL & Restore All Data

> **Tip:** Replace `18` in the PostgreSQL path below with your friend's installed version (e.g., `16`, `17`, or `18`).

### Step 3.1: Create Database User & Database
Run `psql` as the `postgres` superuser:
```powershell
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -U postgres
```
Enter the `postgres` password set during installation, then run these SQL commands inside `psql`:
```sql
CREATE USER agrolink_db_user WITH PASSWORD 'agrolink_db_user_password';
CREATE DATABASE agrolink_db OWNER agrolink_db_user;
\q
```

### Step 3.2: Restore the Full Database Backup
Still in PowerShell inside `C:\Projects\AgroLink`, run:
```powershell
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" `
  -U agrolink_db_user `
  -d agrolink_db `
  -f agrolink_database_backup_file.sql
```
- Enter `agrolink_db_user_password` when prompted.
- Wait a few seconds until it finishes restoring all tables and data.

### Step 3.3: Verify the Data Restored
```powershell
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" `
  -U agrolink_db_user `
  -d agrolink_db `
  -c "SELECT role, COUNT(*) FROM users GROUP BY role;"
```
You should see the counts of `farmer`, `buyer`, and `admin` accounts from your backup.

---

## 4. On YOUR FRIEND'S Laptop — Python Environment & `.env` Setup

### Step 4.1: Create and Activate Virtual Environment
In PowerShell inside `C:\Projects\AgroLink`:
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```
> **If PowerShell blocks `Activate.ps1` with a security/execution policy error**, run this once and retry:
> ```powershell
> Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
> .\venv\Scripts\Activate.ps1
> ```
You should now see `(venv)` at the start of the terminal prompt.

### Step 4.2: Install Python Dependencies
```powershell
pip install -r requirements.txt
```

### Step 4.3: Create and Configure `.env`
Copy `.env.example` to `.env`:
```powershell
Copy-Item .env.example .env
```
Open `.env` in VS Code and set the following values:
```env
FLASK_APP=app.py
FLASK_ENV=development
SECRET_KEY=replace-with-a-long-random-secret-key
DATABASE_URL=postgresql://agrolink_db_user:agrolink_db_user_password@localhost:5432/agrolink_db

# Payment Gateway (SimPay simulated gateway)
PAYMENT_GATEWAY_SECRET=replace-with-another-long-random-secret

# WhatsApp Notifications (use 'console' for local testing without Meta API)
WHATSAPP_PROVIDER=console

# Optional: Google Maps (leave blank if not using live maps right away)
GOOGLE_MAPS_BROWSER_KEY=
GOOGLE_MAPS_SERVER_KEY=
GOOGLE_MAPS_MAP_ID=
```

---

## 5. Run & Verify AgroLink

### Step 5.1: Confirm Database Migrations Are Current
With `(venv)` active:
```powershell
flask db upgrade
```
*(Since the backup already includes `alembic_version`, this will confirm everything is up to date without altering data.)*

### Step 5.2: Start the Application
```powershell
python app.py
```
Open a browser and go to:
```text
http://127.0.0.1:5000
```

### Step 5.3: Quick Smoke-Test Checklist (Over Google Meet)
- [ ] Home page loads cleanly at `http://127.0.0.1:5000`.
- [ ] Marketplace shows existing produce listings and uploaded images.
- [ ] Log in with an existing **farmer**, **buyer**, and **admin** account from the backup.
- [ ] Place a test order and complete a simulated payment using SimPay (e.g., any 16-digit card like `4242 4242 4242 4242`, future expiry `12/30`, any 3-digit CVV).
- [ ] Check `/admin/` dashboard and WhatsApp log (with `WHATSAPP_PROVIDER=console`).

---

## 6. Daily Run Commands (For Your Friend Later)

Whenever your friend wants to start the project again:
```powershell
cd C:\Projects\AgroLink
Get-Service postgresql*
.\venv\Scripts\Activate.ps1
python app.py
```

---

## 7. Quick Troubleshooting (During Google Meet)

| Problem | Fix |
| :--- | :--- |
| `Activate.ps1 cannot be loaded because running scripts is disabled` | Run `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned` once, then re-run `.\venv\Scripts\Activate.ps1`. |
| `psql` or `pg_dump` not recognized | Use the full path: `& "C:\Program Files\PostgreSQL\<version>\bin\psql.exe"`. |
| `connection to server at "localhost", port 5432 failed` | Start PostgreSQL from Windows Services (`services.msc` → `postgresql-x64-...` → Start). |
| `password authentication failed for user "agrolink_db_user"` | Check that `DATABASE_URL` in `.env` matches the password used in `CREATE USER`. |
| Product or profile photos show broken icons | Make sure `static/uploads/` from your laptop was copied into `C:\Projects\AgroLink\static\uploads\`. |
| Map pin-drop says Maps not configured | Normal if `GOOGLE_MAPS_*` keys are blank in `.env`; delivery pricing still works via fallback or after adding Google Maps keys. |
