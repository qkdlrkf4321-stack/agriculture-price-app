import json
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from supabase import create_client

ROOT = Path(__file__).parent
LOCAL_RECORDS = ROOT / "purchase_records.json"
SECRETS = ROOT / ".streamlit" / "secrets.toml"
FIELDS = (
    "purchase_date", "item", "grade", "unit", "purchase_price",
    "market_price", "market_auction_date", "difference",
    "difference_percent", "saved_at",
)


def price_int(value):
    return int(float(str(value or 0).replace(",", "")))


def record_key(record):
    return (
        str(record.get("purchase_date", "")),
        str(record.get("item", "")),
        str(record.get("grade", "")),
        str(record.get("unit", "")),
        price_int(record.get("purchase_price", 0)),
        float(record.get("quantity", 0) or 0),
    )


def main():
    if not LOCAL_RECORDS.exists():
        raise SystemExit("purchase_records.json not found beside this script.")
    if not SECRETS.exists():
        raise SystemExit("Create .streamlit/secrets.toml from the example first.")

    secrets = tomllib.loads(SECRETS.read_text(encoding="utf-8"))
    cfg = secrets.get("supabase", {})
    if not cfg.get("url") or not cfg.get("key") or "YOUR_" in cfg.get("key", ""):
        raise SystemExit("Set the Supabase URL and secret key in secrets.toml.")

    client = create_client(cfg["url"], cfg["key"])
    local_records = json.loads(LOCAL_RECORDS.read_text(encoding="utf-8"))
    existing = client.table("purchase_records").select(
        "purchase_date,item,grade,unit,purchase_price,market_price"
    ).execute().data or []
    known = {record_key(record) for record in existing}
    pending = []
    for record in local_records:
        if not isinstance(record, dict) or not record.get("purchase_date") or not record.get("item"):
            continue
        key = record_key(record)
        if key in known:
            continue
        payload = {field: record[field] for field in FIELDS if field in record}
        payload.setdefault("grade", "")
        payload.setdefault("unit", "")
        pending.append(payload)
        known.add(key)

    if pending:
        client.table("purchase_records").insert(pending).execute()
    print(f"Migration complete: {len(pending)} new records, {len(existing) + len(pending)} total.")


if __name__ == "__main__":
    main()
