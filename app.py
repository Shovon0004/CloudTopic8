import os
import re
import subprocess
import datetime
import logging

import boto3
from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
import mysql.connector
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-key")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BACKUP_DIR = os.getenv("BACKUP_DIR", "backups")
os.makedirs(BACKUP_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_db_config():
    return {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", 3306)),
        "user": os.getenv("DB_USER", "root"),
        "password": os.getenv("DB_PASSWORD", ""),
        "database": os.getenv("DB_NAME", ""),
    }


def get_s3_client():
    kwargs = {"region_name": os.getenv("AWS_REGION", "us-east-1")}
    access_key = os.getenv("AWS_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
    if access_key and secret_key:
        kwargs["aws_access_key_id"] = access_key
        kwargs["aws_secret_access_key"] = secret_key
    return boto3.client("s3", **kwargs)


def is_valid_db_name(name: str) -> bool:
    """Allow standard MySQL identifier characters and prevent SQL injection."""
    return bool(re.fullmatch(r"[A-Za-z0-9_$-]{1,64}", name))


def _mysql_cli_env(password: str) -> dict:
    """Pass MySQL password via MYSQL_PWD to avoid exposing it in process args or hanging on empty passwords."""
    env = os.environ.copy()
    if password:
        env["MYSQL_PWD"] = password
    else:
        env.pop("MYSQL_PWD", None)
    return env


def _safe_backup_path(filename: str) -> str | None:
    """Resolve a filename inside BACKUP_DIR safely, rejecting path traversal."""
    if not filename or os.path.basename(filename) != filename:
        return None
    base_dir = os.path.realpath(BACKUP_DIR)
    target = os.path.realpath(os.path.join(base_dir, filename))
    if not target.startswith(base_dir + os.sep):
        return None
    return target


def _connect():
    """Return a MySQL connection."""
    cfg = get_db_config()
    return mysql.connector.connect(
        host=cfg["host"],
        port=cfg["port"],
        user=cfg["user"],
        password=cfg["password"],
    )


def test_db_connection():
    try:
        conn = _connect()
        conn.close()
        return True, None
    except mysql.connector.Error as e:
        return False, str(e)


def list_databases():
    try:
        conn = _connect()
        cursor = conn.cursor()
        cursor.execute("SHOW DATABASES")
        skip = {"information_schema", "performance_schema", "mysql", "sys"}
        dbs = [row[0] for row in cursor.fetchall() if row[0] not in skip]
        conn.close()
        return dbs
    except mysql.connector.Error:
        return []


def run_backup(database: str) -> dict:
    if not is_valid_db_name(database):
        return {"success": False, "error": "Invalid database name."}

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{database}_{timestamp}.sql"
    filepath = os.path.join(BACKUP_DIR, filename)
    cfg = get_db_config()

    cmd = [
        "mysqldump",
        f"-h{cfg['host']}",
        f"-P{cfg['port']}",
        f"-u{cfg['user']}",
        database,
    ]

    try:
        with open(filepath, "w") as f:
            result = subprocess.run(
                cmd,
                stdout=f,
                stderr=subprocess.PIPE,
                env=_mysql_cli_env(cfg["password"]),
                timeout=120,
            )

        if result.returncode != 0:
            error = result.stderr.decode().strip()
            if os.path.exists(filepath):
                os.remove(filepath)
            return {"success": False, "error": error}

        size = os.path.getsize(filepath)
        return {
            "success": True,
            "filename": filename,
            "filepath": filepath,
            "size": size,
            "timestamp": timestamp,
        }
    except FileNotFoundError:
        return {"success": False, "error": "mysqldump not found. Make sure MySQL client tools are installed."}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Backup timed out after 120 seconds."}
    except Exception as e:
        return {"success": False, "error": str(e)}


def upload_to_s3(filepath: str, filename: str) -> dict:
    bucket = os.getenv("S3_BUCKET_NAME")
    if not bucket:
        return {"success": False, "error": "S3 bucket name not configured."}

    try:
        s3 = get_s3_client()
        s3_key = f"database-backups/{filename}"
        s3.upload_file(filepath, bucket, s3_key)
        return {"success": True, "s3_key": s3_key, "bucket": bucket}
    except FileNotFoundError:
        return {"success": False, "error": "Backup file not found."}
    except NoCredentialsError:
        return {"success": False, "error": "AWS credentials not configured."}
    except (ClientError, S3UploadFailedError, BotoCoreError) as e:
        return {"success": False, "error": str(e)}


def list_s3_backups() -> list:
    bucket = os.getenv("S3_BUCKET_NAME")
    if not bucket:
        return []
    try:
        s3 = get_s3_client()
        response = s3.list_objects_v2(Bucket=bucket, Prefix="database-backups/")
        files = []
        for obj in response.get("Contents", []):
            files.append({
                "key": obj["Key"],
                "filename": obj["Key"].split("/")[-1],
                "size": obj["Size"],
                "last_modified": obj["LastModified"].strftime("%Y-%m-%d %H:%M:%S"),
            })
        files.sort(key=lambda x: x["last_modified"], reverse=True)
        return files
    except Exception as e:
        logger.error("Failed to list S3 backups: %s", e)
        return []


def download_from_s3(s3_key: str, local_path: str) -> dict:
    bucket = os.getenv("S3_BUCKET_NAME")
    try:
        s3 = get_s3_client()
        s3.download_file(bucket, s3_key, local_path)
        return {"success": True}
    except NoCredentialsError:
        return {"success": False, "error": "AWS credentials not configured."}
    except ClientError as e:
        return {"success": False, "error": str(e)}


def restore_database(database: str, filepath: str) -> dict:
    if not is_valid_db_name(database):
        return {"success": False, "error": "Invalid target database name."}

    cfg = get_db_config()

    try:
        conn = _connect()
        cursor = conn.cursor()
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{database}`")
        conn.close()
    except mysql.connector.Error as e:
        return {"success": False, "error": f"Could not create database: {e}"}

    cmd = [
        "mysql",
        f"-h{cfg['host']}",
        f"-P{cfg['port']}",
        f"-u{cfg['user']}",
        database,
    ]

    try:
        with open(filepath, "r") as f:
            result = subprocess.run(
                cmd,
                stdin=f,
                stderr=subprocess.PIPE,
                env=_mysql_cli_env(cfg["password"]),
                timeout=120,
            )

        if result.returncode != 0:
            return {"success": False, "error": result.stderr.decode().strip()}

        return {"success": True}
    except FileNotFoundError:
        return {"success": False, "error": "mysql client not found."}
    except Exception as e:
        return {"success": False, "error": str(e)}


def format_bytes(size: int) -> str:
    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    db_ok, db_err = test_db_connection()
    databases = list_databases() if db_ok else []
    local_backups = sorted(os.listdir(BACKUP_DIR), reverse=True) if os.path.exists(BACKUP_DIR) else []
    s3_backups = list_s3_backups()

    local_backup_info = []
    for f in local_backups:
        fp = os.path.join(BACKUP_DIR, f)
        if os.path.isfile(fp):
            size = os.path.getsize(fp)
            local_backup_info.append({
                "filename": f,
                "size": format_bytes(size),
                "size_raw": size,
            })

    return render_template(
        "index.html",
        db_connected=db_ok,
        db_error=db_err,
        databases=databases,
        local_backups=local_backup_info,
        s3_backups=s3_backups,
        s3_configured=bool(os.getenv("S3_BUCKET_NAME")),
        format_bytes=format_bytes,
    )


@app.route("/backup", methods=["POST"])
def backup():
    database = request.form.get("database", "").strip()

    if not database:
        flash("Please select a database.", "error")
        return redirect(url_for("index"))

    result = run_backup(database)
    if not result["success"]:
        flash(f"Backup failed: {result['error']}", "error")
        return redirect(url_for("index"))

    msg = f"Backup created: {result['filename']} ({format_bytes(result['size'])})"

    # Always upload to S3
    s3_result = upload_to_s3(result["filepath"], result["filename"])
    if s3_result["success"]:
        flash(f"{msg} · Uploaded to S3.", "success")
    else:
        logger.error("S3 upload failed: %s", s3_result["error"])
        flash(f"{msg} · S3 upload failed: {s3_result['error']}", "error")

    return redirect(url_for("index"))


@app.route("/restore", methods=["POST"])
def restore():
    source = request.form.get("source")
    database = request.form.get("restore_db", "").strip()

    if not database:
        flash("Please enter a target database name.", "error")
        return redirect(url_for("index"))

    if not is_valid_db_name(database):
        flash("Invalid target database name. Use only letters, numbers, underscores, hyphens, or $.", "error")
        return redirect(url_for("index"))

    if source == "local":
        filename = request.form.get("local_file", "").strip()
        filepath = _safe_backup_path(filename)
        if not filepath or not os.path.exists(filepath):
            flash("Selected backup file not found.", "error")
            return redirect(url_for("index"))

    elif source == "s3":
        s3_key = request.form.get("s3_key", "").strip()
        filename = os.path.basename(s3_key)
        filepath = _safe_backup_path(f"_restore_{filename}") if filename else None
        if not s3_key or not filepath:
            flash("Invalid S3 backup key.", "error")
            return redirect(url_for("index"))
        dl = download_from_s3(s3_key, filepath)
        if not dl["success"]:
            flash(f"S3 download failed: {dl['error']}", "error")
            return redirect(url_for("index"))
    else:
        flash("Invalid restore source.", "error")
        return redirect(url_for("index"))

    result = restore_database(database, filepath)

    if source == "s3" and os.path.exists(filepath):
        os.remove(filepath)

    if result["success"]:
        flash(f"Database '{database}' restored successfully.", "success")
    else:
        flash(f"Restore failed: {result['error']}", "error")

    return redirect(url_for("index"))


@app.route("/delete-local", methods=["POST"])
def delete_local():
    filename = request.form.get("filename", "").strip()
    filepath = _safe_backup_path(filename)
    if filepath and os.path.exists(filepath) and os.path.isfile(filepath):
        os.remove(filepath)
        flash(f"Deleted: {filename}", "success")
    else:
        flash("File not found.", "error")
    return redirect(url_for("index"))


if __name__ == "__main__":
    debug = os.getenv("FLASK_DEBUG", "false").lower() in ("1", "true", "yes")
    port = int(os.getenv("PORT", 5000))
    app.run(debug=debug, host="0.0.0.0", port=port)
