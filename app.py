#!/usr/bin/env python3
"""
Printer Jobsheet Console App (local-only)
-----------------------------------------
- Python 3.9+ recommended
- Local SQLite DB (jobsheet.db)
- PDF receipts (Company Copy + Customer Copy on one A4 page)
- No cloud/services used
"""
import os
import re
import sys
import sqlite3
from datetime import datetime, date
from pathlib import Path
from typing import Optional, Dict, Any, List

try:
    from fpdf import FPDF, XPos, YPos
except ImportError:
    print("Missing dependency 'fpdf2'. Install with: pip install fpdf2")
    sys.exit(1)

DB_PATH = "jobsheet.db"
OUTPUT_DIR = "receipts"

# --- Customize your shop header here ---
SHOP_NAME = "Orbit Enterprises"
SHOP_ADDRESS = "NO:5/321, LIC COLONY, NEAR HOTEL VASANTHAM, OPP TO NEW BUS STAND, SALEM-636004"
SHOP_PHONE = "Tel: 9095022199, 934422199"
# ---------------------------------------

def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    # Make SQLite more resilient to brief locks
    conn.execute("PRAGMA busy_timeout = 10000")      # 10s
    conn.execute("PRAGMA journal_mode = WAL")        # better read/write concurrency
    conn.execute("PRAGMA synchronous = NORMAL")      # faster, safe enough for this app
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jobsheet (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE,
            date TEXT,
            daily_counter INTEGER,
            customer_name TEXT,
            phone TEXT,
            model TEXT,
            serial TEXT,
            symptom TEXT,
            created_at TEXT
        )
    """)
    conn.commit()
    return conn


def normalize_phone(raw: str) -> str:
    """Keep only digits, then validate as 10-digit (India basic assumption)."""
    digits = re.sub(r"\D", "", raw or "")
    return digits

def validate_required(prompt_value: str, field_name: str) -> str:
    if not prompt_value or not prompt_value.strip():
        raise ValueError(f"{field_name} is required.")
    return prompt_value.strip()

def get_daily_next_counter(conn: sqlite3.Connection, d: date) -> int:
    d_str = d.isoformat()
    cur = conn.execute("SELECT COALESCE(MAX(daily_counter), 0) FROM jobsheet WHERE date = ?", (d_str,))
    max_ctr = cur.fetchone()[0] or 0
    return max_ctr + 1

def generate_code(d: date, daily_counter: int) -> str:
    return f"{d.strftime('%Y%m%d')}-{daily_counter:03d}"

def insert_jobsheet(conn: sqlite3.Connection, record: Dict[str, Any]) -> int:
    columns = ",".join(record.keys())
    placeholders = ",".join(["?"] * len(record))
    cur = conn.execute(
        f"INSERT INTO jobsheet ({columns}) VALUES ({placeholders})",
        list(record.values())
    )
    conn.commit()
    return cur.lastrowid

def fetch_jobs_by(conn: sqlite3.Connection, customer: Optional[str], phone: Optional[str], serial: Optional[str]) -> List[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    query = "SELECT * FROM jobsheet WHERE 1=1"
    params = []
    if customer:
        query += " AND customer_name LIKE ?"
        params.append(f"%{customer.strip()}%")
    if phone:
        digits = normalize_phone(phone)
        query += " AND phone LIKE ?"
        params.append(f"%{digits}%")
    if serial:
        query += " AND serial LIKE ?"
        params.append(f"%{serial.strip()}%")
    query += " ORDER BY datetime(created_at) DESC"
    cur = conn.execute(query, params)
    return cur.fetchall()

class _A4TwoCopyPDF(FPDF):
    def header(self):
        # We'll customize header inside the copy add function instead.
        pass

def _draw_copy(pdf: _A4TwoCopyPDF, label: str, meta: Dict[str, str]):
    # Rectangle for the copy area
    left_margin = 10
    right_margin = 200
    top = pdf.get_y()
    box_height = 135  # roughly half page, leaving small gap
    
    pdf.set_line_width(0.3)
    pdf.rect(left_margin, top, right_margin - left_margin, box_height)
    pdf.set_xy(left_margin + 2, top + 3)
    
    # Header: Shop info + label
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 8, f"{SHOP_NAME}  -  {label}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 5, f"{SHOP_ADDRESS}", ln=1)
    pdf.cell(0, 5, f"Phone: {SHOP_PHONE}", ln=1)
    pdf.ln(2)
    
    # Meta line
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(95, 6, f"Jobsheet Code: {meta['code']}", border=0)
    pdf.cell(0, 6, f"Timestamp: {meta['created_at']}", ln=1)
    
    pdf.ln(1)
    # Table header
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(60, 8, "Field", 1, 0, "C")
    pdf.cell(0, 8, "Value", 1, 1, "C")
    
    # Rows
    pdf.set_font("Helvetica", "", 10)
    def row(key, val):
        # Wrap value if too long
        start_x = pdf.get_x()
        start_y = pdf.get_y()
        pdf.multi_cell(60, 8, key, border=1)
        end_x = pdf.get_x()
        end_y = pdf.get_y()
        # Move to the right cell
        pdf.set_xy(start_x + 60, start_y)
        # Compute height used by left cell to match height on right
        height = end_y - start_y
        # Prepare value text with wrapping
        x = pdf.get_x()
        y = pdf.get_y()
        w = 130
        # Draw bordered multi_cell for value.
        # We simulate a bordered multicell by drawing a rect afterward.
        before_y = pdf.get_y()
        pdf.multi_cell(w, 8, val or "-", border=0)
        after_y = pdf.get_y()
        used_h = after_y - before_y
        # Align box heights
        h = max(height, used_h) or 8
        # Draw border rectangle for the value
        pdf.rect(x, y, w, h)
        # Set cursor at end of row
        pdf.set_xy(start_x, max(end_y, y + h))
    
    row("Customer Name", meta["customer_name"])
    row("Phone", meta["phone"])
    row("Printer Model", meta["model"])
    row("Serial Number", meta["serial"])
    row("Reported Symptom", meta["symptom"])
    
    pdf.ln(2)
    pdf.set_font("Helvetica", "I", 9)
    pdf.cell(0, 5, "Note: Keep this receipt safe. Present it when collecting your device.", ln=1)
    pdf.ln(1)

def generate_pdf(record: Dict[str, Any], output_dir: str = OUTPUT_DIR) -> str:
    os.makedirs(output_dir, exist_ok=True)
    safe_customer = re.sub(r"[^A-Za-z0-9_-]+", "_", record["customer_name"]).strip("_") or "customer"
    filename = f"jobsheet_{record['code']}_{safe_customer}.pdf"
    path = os.path.join(output_dir, filename)

    pdf = _A4TwoCopyPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=False, margin=10)
    pdf.add_page()
    
    meta = {
        "code": record["code"],
        "created_at": record["created_at"],
        "customer_name": record["customer_name"],
        "phone": record["phone"],
        "model": record["model"],
        "serial": record["serial"],
        "symptom": record["symptom"],
    }
    # Company copy (top half)
    pdf.set_y(10)
    _draw_copy(pdf, "Company Copy", meta)
    # Divider line
    pdf.set_draw_color(0, 0, 0)
    pdf.set_line_width(0.2)
    pdf.line(10, 147, 200, 147)
    # Customer copy (bottom half)
    pdf.set_y(150)
    _draw_copy(pdf, "Customer Copy", meta)
    
    pdf.output(path)
    return path

def open_file(path: str):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            import subprocess
            subprocess.run(["open", path], check=False)
        else:
            import subprocess
            subprocess.run(["xdg-open", path], check=False)
    except Exception:
        pass  # If opening fails, we still return the path.

def create_jobsheet_flow(conn: sqlite3.Connection):
    print("\n-- Create New Jobsheet --")
    try:
        customer_name = validate_required(input("Customer Name: "), "Customer Name")
        phone_raw = validate_required(input("Phone (10 digits): "), "Phone")
        phone = normalize_phone(phone_raw)
        if len(phone) != 10:
            print("❌ Phone must be exactly 10 digits.")
            return
        model = validate_required(input("Printer Model: "), "Printer Model")
        serial = validate_required(input("Serial Number: "), "Serial Number")
        symptom = validate_required(input("Reported Symptom: "), "Reported Symptom")
    except ValueError as e:
        print(f"❌ {e}")
        return
    
    today = date.today()
    daily_counter = get_daily_next_counter(conn, today)
    code = generate_code(today, daily_counter)
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    record = {
        "code": code,
        "date": today.isoformat(),
        "daily_counter": daily_counter,
        "customer_name": customer_name,
        "phone": phone,
        "model": model,
        "serial": serial,
        "symptom": symptom,
        "created_at": created_at
    }
    try:
        insert_jobsheet(conn, record)
    except sqlite3.IntegrityError as e:
        print(f"❌ Failed to save jobsheet (possible duplicate code): {e}")
        return
    
    pdf_path = generate_pdf(record, OUTPUT_DIR)
    print(f"✅ Saved! Code: {code}")
    print(f"📄 PDF: {pdf_path}")
    open_file(pdf_path)

def search_flow(conn: sqlite3.Connection):
    print("\n-- Search Jobsheets --")
    print("Enter search terms (leave blank to skip a field):")
    customer = input("Customer Name contains: ").strip() or None
    phone = input("Phone contains (digits only): ").strip() or None
    serial = input("Serial contains: ").strip() or None
    
    rows = fetch_jobs_by(conn, customer, phone, serial)
    if not rows:
        print("No results.")
        return
    print(f"Found {len(rows)} result(s):\n")
    for r in rows[:50]:  # basic cap to avoid flooding
        print(f"[{r['code']}] {r['customer_name']} | {r['phone']} | {r['model']} | {r['serial']} | {r['symptom']} | {r['created_at']}")
    if len(rows) > 50:
        print("... (showing first 50)")

def main_menu():
    conn = init_db()
    print("Printer Jobsheet Console App")
    print("----------------------------")
    try:
        while True:
            print("\nChoose an option:")
            print("1. Create new jobsheet")
            print("2. Search jobsheet")
            print("3. Exit")
            choice = input("> ").strip()
            if choice == "1":
                create_jobsheet_flow(conn)
            elif choice == "2":
                search_flow(conn)
            elif choice == "3":
                print("Bye!")
                break
            else:
                print("Invalid option. Please choose 1, 2, or 3.")
    finally:
        try:
            conn.close()
        except:
            pass

# def main_menu():
#     conn = init_db()
#     print("Printer Jobsheet Console App")
#     print("----------------------------")
#     while True:
#         print("\nChoose an option:")
#         print("1. Create new jobsheet")
#         print("2. Search jobsheet")
#         print("3. Exit")
#         choice = input("> ").strip()
#         if choice == "1":
#             create_jobsheet_flow(conn)
#         elif choice == "2":
#             search_flow(conn)
#         elif choice == "3":
#             print("Bye!")
#             break
#         else:
#             print("Invalid option. Please choose 1, 2, or 3.")

if __name__ == "__main__":
    try:
        main_menu()
    except KeyboardInterrupt:
        print("\nInterrupted by user. Exiting...")
        sys.exit(0)
