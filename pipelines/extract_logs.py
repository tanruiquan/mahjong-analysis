import argparse
import base64
import bz2
import re
import sqlite3
from pathlib import Path


def decompress_log_content(content):
    if isinstance(content, bytes):
        compressed = content
    else:
        text = content.strip()
        try:
            compressed = text.encode("latin-1")
        except UnicodeEncodeError:
            compressed = text.encode("utf-8")

        if not compressed.startswith(b"BZh"):
            try:
                compressed = base64.b64decode(text, validate=True)
            except ValueError as exc:
                raise ValueError("log_content is not bzip2 data or Base64-encoded bzip2 data") from exc

    if not compressed.startswith(b"BZh"):
        raise ValueError("log_content does not have the bzip2 header")

    return bz2.decompress(compressed)


def main():
    parser = argparse.ArgumentParser(description="Extract bzip2-compressed XML from a SQLite database")
    parser.add_argument("database", help="Path to the SQLite database")
    parser.add_argument("-o", "--output", default="extracted_xml", help="Output directory")
    args = parser.parse_args()

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(args.database) as conn:
        rows = conn.execute(
            "SELECT log_id, log_content FROM logs "
            "WHERE log_content IS NOT NULL ORDER BY log_id"
        )

        for log_id, content in rows:
            xml = decompress_log_content(content)
            safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(log_id))
            destination = output_dir / f"{safe_id}.xml"
            destination.write_bytes(xml)
            print(f"Extracted {destination}")


if __name__ == "__main__":
    main()