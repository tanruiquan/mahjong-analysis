import sqlite3
from pathlib import Path

source_dir = Path("data/01_raw")
output_db = Path("data/02_intermediate/merged.db")
output_db.parent.mkdir(parents=True, exist_ok=True)

columns = (
    "log_id",
    "is_tonpusen",
    "is_hirosima",
    "is_processed",
    "was_error",
    "log_content",
    "log_hash",
)
column_sql = ", ".join(columns)
placeholders = ", ".join("?" for _ in columns)

with sqlite3.connect(output_db) as target:
    target.execute("""
        CREATE TABLE IF NOT EXISTS logs (
            log_id TEXT PRIMARY KEY,
            is_tonpusen INT,
            is_hirosima INT,
            is_processed INT,
            was_error INT,
            log_content TEXT,
            log_hash TEXT
        )
    """)

    for source_db in sorted(source_dir.glob("*.db")):
        print(f"Merging {source_db}")
        with sqlite3.connect(source_db) as source:
            rows = source.execute(f"SELECT {column_sql} FROM logs")
            while batch := rows.fetchmany(1000):
                target.executemany(
                    f"INSERT OR IGNORE INTO logs ({column_sql}) "
                    f"VALUES ({placeholders})",
                    batch,
                )

print(f"Merged database: {output_db}")
