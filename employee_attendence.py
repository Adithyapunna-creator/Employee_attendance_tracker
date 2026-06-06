import sqlite3
import os
import csv
import getpass
from datetime import datetime, date, time, timedelta
from dataclasses import dataclass
from typing import Optional, List, Tuple

# ==========================================
# 1. MODELS
# ==========================================
@dataclass
class Employee:
    emp_id: str
    name: str

# ==========================================
# 2. DATABASE & CORE LOGIC
# ==========================================
class AttendanceManager:
    def __init__(self, db_path: str = "attendance.db", log_dir: str = "logs"):
        self.db_path = db_path
        self.log_dir = log_dir
        os.makedirs(self.log_dir, exist_ok=True)
        self._ensure_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_db(self):
        conn = self._connect()
        try:
            cur = conn.cursor()
            # Create base table if it doesn't exist (no UNIQUE constraint)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS attendance (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    emp_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    date TEXT NOT NULL,
                    checkin TEXT,
                    checkout TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS employees (
                    emp_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL
                )
                """
            )
            conn.commit()

            # Check for legacy unique index on emp_id,date and migrate if present
            # (SQLite stores UNIQUE as an index)
            cur.execute("PRAGMA index_list('attendance')")
            indexes = cur.fetchall()
            need_migrate = False
            for idx in indexes:
                # idx: (seq, name, unique, origin, partial)
                if idx[2]:
                    idx_name = idx[1]
                    cur.execute(f"PRAGMA index_info('{idx_name}')")
                    cols = [r[2] for r in cur.fetchall()]
                    if cols == ['emp_id', 'date'] or cols == ['date', 'emp_id']:
                        need_migrate = True
                        break

            if need_migrate:
                # create a new table without the UNIQUE constraint and copy data
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS attendance_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        emp_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        date TEXT NOT NULL,
                        checkin TEXT,
                        checkout TEXT
                    )
                    """
                )
                cur.execute(
                    "INSERT OR IGNORE INTO attendance_new (emp_id, name, date, checkin, checkout) SELECT emp_id, name, date, checkin, checkout FROM attendance"
                )
                cur.execute("DROP TABLE attendance")
                cur.execute("ALTER TABLE attendance_new RENAME TO attendance")
                conn.commit()
        finally:
            conn.close()

    def get_employee(self, emp_id: str) -> Optional[Employee]:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT emp_id, name FROM employees WHERE emp_id=?", (emp_id,))
            row = cur.fetchone()
            if row:
                return Employee(emp_id=row["emp_id"], name=row["name"])
            return None
        finally:
            conn.close()

    def add_or_update_employee(self, emp_id: str, name: str) -> Tuple[bool, str]:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT name FROM employees WHERE emp_id=?", (emp_id,))
            row = cur.fetchone()
            if row:
                existing_name = row["name"]
                if existing_name == name:
                    return True, f"Employee ID {emp_id} already exists with the same name '{name}'. No update needed."
                cur.execute("UPDATE employees SET name=? WHERE emp_id=?", (name, emp_id))
                conn.commit()
                return True, (
                    f"Warning: Employee ID '{emp_id}' already exists. "
                    f"Updated name from '{existing_name}' to '{name}'."
                )
            cur.execute("INSERT INTO employees (emp_id, name) VALUES (?, ?)", (emp_id, name))
            conn.commit()
            return True, f"Employee {emp_id} saved as {name}."
        except Exception as e:
            return False, f"Database error: {e}"
        finally:
            conn.close()

    def employee_exists(self, emp_id: str) -> bool:
        return self.get_employee(emp_id) is not None

    def _today_str(self) -> str:
        return date.today().isoformat()

    def _format_duration(self, checkin: Optional[str], checkout: Optional[str]) -> Optional[str]:
        if not checkin or not checkout:
            return None
        try:
            start = datetime.strptime(checkin, "%H:%M:%S")
            end = datetime.strptime(checkout, "%H:%M:%S")
            if end < start:
                end += timedelta(days=1)
            duration = end - start
            hours = duration.seconds // 3600
            minutes = (duration.seconds % 3600) // 60
            seconds = duration.seconds % 60
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        except ValueError:
            return None

    def check_in(self, employee: Employee) -> Tuple[bool, str]:
        if not self.employee_exists(employee.emp_id):
            return False, "Employee not registered. Ask an admin to add or update your details."

        stored_employee = self.get_employee(employee.emp_id)
        d = self._today_str()
        now = datetime.now().strftime("%H:%M:%S")
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT id FROM attendance WHERE emp_id=? AND date=? AND checkin IS NOT NULL AND checkout IS NULL ORDER BY id DESC LIMIT 1",
                (employee.emp_id, d),
            )
            open_row = cur.fetchone()
            if open_row:
                return False, "There is an open session. Please check out before checking in again."

            cur.execute(
                "INSERT INTO attendance (emp_id, name, date, checkin) VALUES (?, ?, ?, ?)",
                (stored_employee.emp_id, stored_employee.name, d, now),
            )
            conn.commit()
            msg = f"Checked in {stored_employee.name} at {now} on {d}"
            self._append_log(msg)
            return True, msg
        except Exception as e:
            return False, f"Database error: {e}"
        finally:
            conn.close()

    def check_out(self, emp_id: str) -> Tuple[bool, str]:
        if not self.employee_exists(emp_id):
            return False, "Employee not registered. Ask an admin to add or update your details."

        d = self._today_str()
        now = datetime.now().strftime("%H:%M:%S")
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT id, name, checkin, checkout FROM attendance WHERE emp_id=? AND date=? AND checkout IS NULL ORDER BY id DESC LIMIT 1",
                (emp_id, d),
            )
            row = cur.fetchone()
            if not row:
                return False, "No open session found for today."
            if not row["checkin"]:
                return False, "Cannot check out without a check-in."
            cur.execute(
                "UPDATE attendance SET checkout=? WHERE id=?", (now, row["id"]) 
            )
            conn.commit()
            msg = f"Checked out {row['name']} at {now} on {d}"
            self._append_log(msg)
            return True, msg
        except Exception as e:
            return False, f"Database error: {e}"
        finally:
            conn.close()

    def get_records(self, date_filter: Optional[str] = None, emp_id: Optional[str] = None) -> List[sqlite3.Row]:
        conn = self._connect()
        try:
            cur = conn.cursor()
            q = "SELECT emp_id, name, date, checkin, checkout FROM attendance"
            clauses = []
            params = []
            if date_filter:
                clauses.append("date=?")
                params.append(date_filter)
            if emp_id:
                clauses.append("emp_id=?")
                params.append(emp_id)
            if clauses:
                q += " WHERE " + " AND ".join(clauses)
            q += " ORDER BY date, emp_id"
            cur.execute(q, params)
            return cur.fetchall()
        finally:
            conn.close()

    def export_csv(self, file_path: str) -> Tuple[bool, str]:
        try:
            records = self.get_records()
            with open(file_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["emp_id", "name", "date", "checkin", "checkout"])
                for r in records:
                    writer.writerow([r["emp_id"], r["name"], r["date"], r["checkin"], r["checkout"]])
            msg = f"Exported {len(records)} records to {file_path}"
            self._append_log(msg)
            return True, msg
        except Exception as e:
            return False, f"Export error: {e}"

    def _append_log(self, message: str):
        ts = datetime.now().isoformat(sep=" ")
        filename = os.path.join(self.log_dir, f"attendance_{date.today().isoformat()}.log")
        try:
            with open(filename, "a", encoding="utf-8") as f:
                f.write(f"{ts} - {message}\n")
        except Exception:
            pass

# ==========================================
# 3. COMMAND-LINE INTERFACE (CLI)
# ==========================================
def _input_nonempty(prompt: str) -> str:
    while True:
        v = input(prompt).strip()
        if v:
            return v
        print("Input cannot be empty.")

def run_cli():
    mgr = AttendanceManager(db_path="attendance.db", log_dir="logs")

    def employee_flow():
        print("\n-- Employee Check-in / Check-out --")
        emp_id = _input_nonempty("Employee ID: ")
        employee = mgr.get_employee(emp_id)
        if not employee:
            print("Employee not registered. Ask an admin to add or update your details.")
            return

        print(f"Welcome, {employee.name}.")
        print("1) Check-in\n2) Check-out\n3) Back")
        choice = input("Choose: ").strip()
        
        if choice == "1":
            ok, msg = mgr.check_in(employee)
            print(msg)
        elif choice == "2":
            ok, msg = mgr.check_out(emp_id)
            print(msg)

    def admin_flow():
        # Using getpass so the password is hidden while typing
        pwd = getpass.getpass("Admin password: ")
        if pwd != "admin":
            print("Invalid password.")
            return
            
        while True:
            print("\n-- Admin Menu --")
            print("1) View summary by date\n2) Search by employee ID\n3) Add/update employee\n4) Export CSV\n5) Back")
            c = input("Choose: ").strip()
            
            if c == "1":
                d = input(f"Date (YYYY-MM-DD) [default {date.today().isoformat()}]: ").strip() or date.today().isoformat()
                recs = mgr.get_records(date_filter=d)
                if not recs:
                    print("No records found.")
                for r in recs:
                    duration = mgr._format_duration(r['checkin'], r['checkout'])
                    duration_text = f" dur:{duration}" if duration else ""
                    print(f"{r['date']} | {r['emp_id']} | {r['name']} | in:{r['checkin']} out:{r['checkout']}{duration_text}")
            
            elif c == "2":
                eid = _input_nonempty("Employee ID: ")
                recs = mgr.get_records(emp_id=eid)
                if not recs:
                    print("No records found.")
                for r in recs:
                    duration = mgr._format_duration(r['checkin'], r['checkout'])
                    duration_text = f" dur:{duration}" if duration else ""
                    print(f"{r['date']} | {r['emp_id']} | {r['name']} | in:{r['checkin']} out:{r['checkout']}{duration_text}")
            
            elif c == "3":
                eid = _input_nonempty("Employee ID: ")
                name = _input_nonempty("Employee name: ")
                ok, msg = mgr.add_or_update_employee(eid, name)
                print(msg)
            
            elif c == "4":
                path = input("CSV file path [attendance_export.csv]: ").strip() or "attendance_export.csv"
                ok, msg = mgr.export_csv(path)
                print(msg)
            
            elif c == "5":
                break
            else:
                print("Invalid choice")

    print("=================================")
    print("   Employee Attendance Tracker   ")
    print("=================================")
    
    while True:
        print("\nMain Menu:\n1) Admin\n2) Employee\n3) Exit")
        choice = input("Choose: ").strip()
        
        if choice == "1":
            admin_flow()
        elif choice == "2":
            employee_flow()
        elif choice == "3":
            print("Goodbye!")
            break
        else:
            print("Invalid choice")

# ==========================================
# 4. EXECUTION
# ==========================================
if __name__ == "__main__":
    try:
        run_cli()
    except KeyboardInterrupt:
        print("\nExited by user")