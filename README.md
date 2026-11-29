# Cloud-Based Database Backup and Restoration System

A straightforward Flask web app for backing up MySQL databases and storing them on Amazon S3.

## Stack

- **Backend** — Python 3, Flask
- **Database** — MySQL (via `mysql-connector-python`)
- **Cloud Storage** — Amazon S3 (via `boto3`)
- **Frontend** — Plain HTML + CSS (no frameworks)

## Project Structure

```
CloudProject/
├── app.py                  # Flask application
├── requirements.txt
├── .env.example            # Configuration template
├── backups/                # Local .sql backup files
├── templates/
│   └── index.html
└── static/
    └── css/
        └── style.css
```

## Setup

### 1. Create the virtual environment

```bash
cd CloudProject
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure environment variables

```bash
cp .env.example .env
nano .env          # fill in your MySQL and AWS credentials
```

`.env` values:

| Key | Description |
|-----|-------------|
| `DB_HOST` | MySQL host (usually `localhost`) |
| `DB_PORT` | MySQL port (default `3306`) |
| `DB_USER` | MySQL username |
| `DB_PASSWORD` | MySQL password |
| `DB_NAME` | (optional) default database name |
| `AWS_ACCESS_KEY_ID` | AWS IAM key ID |
| `AWS_SECRET_ACCESS_KEY` | AWS IAM secret key |
| `AWS_REGION` | S3 bucket region (e.g. `us-east-1`) |
| `S3_BUCKET_NAME` | Name of your S3 bucket |
| `SECRET_KEY` | Flask session secret (any random string) |

### 3. Install MySQL client tools (Ubuntu)

```bash
sudo apt-get install -y mysql-client
```

### 4. Run

```bash
source venv/bin/activate
python app.py
```

Open `http://localhost:5000` in your browser.

---

## Features

- **Backup** — select a database, click "Run Backup", a `.sql` dump is created locally
- **Upload to S3** — optional checkbox uploads the dump to your S3 bucket automatically
- **Local backups table** — view size, restore from file, or delete
- **S3 backups table** — view all remote backups, restore by downloading and importing
- **Status badges** — header shows MySQL and S3 connection state at a glance

## Notes

- System databases (`information_schema`, `mysql`, `performance_schema`, `sys`) are hidden.
- The restore operation creates the target database if it does not exist.
- Temporary S3-downloaded files are removed after a successful restore.
