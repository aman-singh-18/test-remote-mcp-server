
from fastmcp import FastMCP
import os
import json
import math
import sqlite3
import aiosqlite
import tempfile
import calendar

from datetime import date as Date
from contextlib import closing, asynccontextmanager


# ===================== CONFIGURATION =====================

TEMP_DIR = tempfile.gettempdir()

DB_PATH = os.getenv(
    "EXPENSE_DB_PATH",
    os.path.join(TEMP_DIR, "expenses.db")
)

CATEGORIES_PATH = os.path.join(
    os.path.dirname(__file__),
    "categories.json"
)

mcp = FastMCP("ExpenseTracker")

DEFAULT_CATEGORIES = [
    "Food & Dining",
    "Transportation",
    "Shopping",
    "Entertainment",
    "Bills & Utilities",
    "Healthcare",
    "Travel",
    "Education",
    "Business",
    "Other"
]


# ===================== DATABASE INITIALIZATION =====================

def init_db():
    with closing(sqlite3.connect(DB_PATH)) as conn:

        conn.execute("PRAGMA journal_mode=WAL")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                category TEXT NOT NULL,
                subcategory TEXT DEFAULT '',
                note TEXT DEFAULT ''
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS budgets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month TEXT NOT NULL,
                category TEXT NOT NULL,
                amount REAL NOT NULL CHECK(amount > 0),
                UNIQUE(month, category)
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_expense_date
            ON expenses(date)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_expense_category
            ON expenses(category)
        """)

        conn.commit()


init_db()


# ===================== HELPER FUNCTIONS =====================

@asynccontextmanager
async def get_db():
    async with aiosqlite.connect(DB_PATH, timeout=10) as conn:
        conn.row_factory = aiosqlite.Row
        yield conn


def error(message: str):
    return {
        "status": "error",
        "message": message
    }


def validate_date(value: str):
    parsed = Date.fromisoformat(value)

    if parsed.isoformat() != value:
        raise ValueError("Date must be in YYYY-MM-DD format.")

    return value


def validate_date_range(start_date: str, end_date: str):
    validate_date(start_date)
    validate_date(end_date)

    if start_date > end_date:
        raise ValueError("Start date cannot exceed end date.")


def validate_amount(amount: float):
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Amount must be a positive finite number.")


def month_range(month: str):
    first = Date.fromisoformat(f"{month}-01")

    if first.strftime("%Y-%m") != month:
        raise ValueError("Month must be in YYYY-MM format.")

    last_day = calendar.monthrange(
        first.year, first.month
    )[1]

    last = first.replace(day=last_day)

    return first.isoformat(), last.isoformat()


async def fetch_all(conn, query, params=()):
    async with conn.execute(query, params) as cursor:
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def fetch_one(conn, query, params=()):
    async with conn.execute(query, params) as cursor:
        row = await cursor.fetchone()
        return dict(row) if row else None


def load_categories():
    try:
        with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"categories": DEFAULT_CATEGORIES}


# ===================== 1. ADD EXPENSE =====================

@mcp.tool()
async def add_expense(
    date: str,
    amount: float,
    category: str,
    subcategory: str = "",
    note: str = ""
):
    """Add a new expense. Date format: YYYY-MM-DD."""

    try:
        validate_date(date)
        validate_amount(amount)

        if not category.strip():
            return error("Category cannot be empty.")

        async with get_db() as conn:

            cursor = await conn.execute("""
                INSERT INTO expenses
                (date, amount, category, subcategory, note)
                VALUES (?, ?, ?, ?, ?)
            """, (
                date,
                amount,
                category.strip(),
                subcategory,
                note
            ))

            expense_id = cursor.lastrowid
            await conn.commit()

            return {
                "status": "success",
                "id": expense_id,
                "amount": amount,
                "category": category.strip(),
                "message": "Expense added successfully."
            }

    except Exception as e:
        return error(str(e))


# ===================== 2. LIST EXPENSES =====================

@mcp.tool()
async def list_expenses(
    start_date: str,
    end_date: str,
    category: str | None = None,
    limit: int = 100,
    offset: int = 0
):
    """List expenses within a date range, with optional category filtering."""

    try:
        validate_date_range(start_date, end_date)

        query = """
            SELECT * FROM expenses
            WHERE date BETWEEN ? AND ?
        """

        params = [start_date, end_date]

        if category:
            query += " AND category = ? COLLATE NOCASE"
            params.append(category)

        query += " ORDER BY date DESC, id DESC LIMIT ? OFFSET ?"

        params.extend([
            max(1, min(limit, 500)),
            max(0, offset)
        ])

        async with get_db() as conn:
            return await fetch_all(conn, query, params)

    except Exception as e:
        return error(str(e))


# ===================== 3. GET SINGLE EXPENSE =====================

@mcp.tool()
async def get_expense(expense_id: int):
    """Retrieve a particular expense using its unique ID."""

    try:
        async with get_db() as conn:

            expense = await fetch_one(
                conn,
                "SELECT * FROM expenses WHERE id = ?",
                (expense_id,)
            )

            return expense or error("Expense not found.")

    except Exception as e:
        return error(str(e))


# ===================== 4. DELETE EXPENSE =====================

@mcp.tool()
async def delete_expense(
    expense_id: int,
    confirm: bool = False
):
    """Delete an expense by ID. Obtain user confirmation before deletion."""

    try:
        async with get_db() as conn:

            expense = await fetch_one(
                conn,
                "SELECT * FROM expenses WHERE id = ?",
                (expense_id,)
            )

            if not expense:
                return error("Expense not found.")

            if not confirm:
                return {
                    "status": "confirmation_required",
                    "expense": expense,
                    "message": "Confirm before deleting this expense."
                }

            cursor = await conn.execute(
                "DELETE FROM expenses WHERE id = ?",
                (expense_id,)
            )

            await conn.commit()

            if cursor.rowcount == 0:
                return error("Expense no longer exists.")

            return {
                "status": "success",
                "deleted_expense": expense,
                "message": "Expense deleted successfully."
            }

    except Exception as e:
        return error(str(e))


# ===================== 5. UPDATE EXPENSE =====================

@mcp.tool()
async def update_expense(
    expense_id: int,
    date: str | None = None,
    amount: float | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    note: str | None = None
):
    """Update selected fields of an existing expense."""

    try:
        if date is not None:
            validate_date(date)

        if amount is not None:
            validate_amount(amount)

        if category is not None:
            category = category.strip()

            if not category:
                return error("Category cannot be empty.")

        fields = {
            "date": date,
            "amount": amount,
            "category": category,
            "subcategory": subcategory,
            "note": note
        }

        updates = []
        params = []

        for field, value in fields.items():
            if value is not None:
                updates.append(f"{field} = ?")
                params.append(value)

        if not updates:
            return error("No fields provided for update.")

        params.append(expense_id)

        async with get_db() as conn:

            cursor = await conn.execute(
                f"""
                UPDATE expenses
                SET {', '.join(updates)}
                WHERE id = ?
                """,
                params
            )

            await conn.commit()

            if cursor.rowcount == 0:
                return error("Expense not found.")

            updated = await fetch_one(
                conn,
                "SELECT * FROM expenses WHERE id = ?",
                (expense_id,)
            )

            return {
                "status": "success",
                "expense": updated
            }

    except Exception as e:
        return error(str(e))


# ===================== 6. SEARCH EXPENSES =====================

@mcp.tool()
async def search_expenses(
    keyword: str,
    limit: int = 50
):
    """Search expenses by category, subcategory or note."""

    try:
        if not keyword.strip():
            return error("Search keyword cannot be empty.")

        pattern = f"%{keyword}%"

        async with get_db() as conn:

            return await fetch_all(conn, """
                SELECT * FROM expenses
                WHERE category LIKE ?
                OR subcategory LIKE ?
                OR note LIKE ?
                ORDER BY date DESC, id DESC
                LIMIT ?
            """, (
                pattern,
                pattern,
                pattern,
                max(1, min(limit, 500))
            ))

    except Exception as e:
        return error(str(e))


# ===================== 7. SUMMARIZE EXPENSES =====================

@mcp.tool()
async def summarize(
    start_date: str,
    end_date: str,
    category: str | None = None
):
    """Summarize expenses by category within a date range."""

    try:
        validate_date_range(start_date, end_date)

        query = """
            SELECT
                category,
                ROUND(SUM(amount), 2) AS total_amount,
                COUNT(*) AS count
            FROM expenses
            WHERE date BETWEEN ? AND ?
        """

        params = [start_date, end_date]

        if category:
            query += " AND category = ? COLLATE NOCASE"
            params.append(category)

        query += """
            GROUP BY category COLLATE NOCASE
            ORDER BY total_amount DESC
        """

        async with get_db() as conn:
            return await fetch_all(conn, query, params)

    except Exception as e:
        return error(str(e))


# ===================== 8. TOTAL EXPENSES =====================

@mcp.tool()
async def get_total_expenses(
    start_date: str,
    end_date: str,
    category: str | None = None
):
    """Calculate total and average spending within a date range."""

    try:
        validate_date_range(start_date, end_date)

        query = """
            SELECT
                ROUND(COALESCE(SUM(amount), 0), 2)
                    AS total_expenses,
                COUNT(*) AS transaction_count,
                ROUND(COALESCE(AVG(amount), 0), 2)
                    AS average_expense
            FROM expenses
            WHERE date BETWEEN ? AND ?
        """

        params = [start_date, end_date]

        if category:
            query += " AND category = ? COLLATE NOCASE"
            params.append(category)

        async with get_db() as conn:
            return await fetch_one(conn, query, params)

    except Exception as e:
        return error(str(e))


# ===================== 9. TOP EXPENSES =====================

@mcp.tool()
async def get_top_expenses(
    start_date: str,
    end_date: str,
    limit: int = 5
):
    """Find the highest individual expenses within a date range."""

    try:
        validate_date_range(start_date, end_date)

        async with get_db() as conn:

            return await fetch_all(conn, """
                SELECT * FROM expenses
                WHERE date BETWEEN ? AND ?
                ORDER BY amount DESC, id DESC
                LIMIT ?
            """, (
                start_date,
                end_date,
                max(1, min(limit, 100))
            ))

    except Exception as e:
        return error(str(e))


# ===================== 10. MONTHLY REPORT =====================

@mcp.tool()
async def monthly_report(month: str):
    """Generate a detailed spending report. Month format: YYYY-MM."""

    try:
        start_date, end_date = month_range(month)

        async with get_db() as conn:

            totals = await fetch_one(conn, """
                SELECT
                    ROUND(COALESCE(SUM(amount), 0), 2)
                        AS total_spent,
                    COUNT(*) AS transaction_count,
                    ROUND(COALESCE(AVG(amount), 0), 2)
                        AS average_transaction,
                    ROUND(COALESCE(MAX(amount), 0), 2)
                        AS highest_expense
                FROM expenses
                WHERE date BETWEEN ? AND ?
            """, (start_date, end_date))

            breakdown = await fetch_all(conn, """
                SELECT
                    category,
                    ROUND(SUM(amount), 2) AS amount,
                    COUNT(*) AS transactions
                FROM expenses
                WHERE date BETWEEN ? AND ?
                GROUP BY category COLLATE NOCASE
                ORDER BY amount DESC
            """, (start_date, end_date))

            daily_spending = await fetch_all(conn, """
                SELECT
                    date,
                    ROUND(SUM(amount), 2) AS amount
                FROM expenses
                WHERE date BETWEEN ? AND ?
                GROUP BY date
                ORDER BY date
            """, (start_date, end_date))

            total = totals["total_spent"]

            for item in breakdown:
                item["percentage"] = round(
                    item["amount"] / total * 100, 2
                ) if total else 0

            today = Date.today()
            first = Date.fromisoformat(start_date)
            last = Date.fromisoformat(end_date)

            days_elapsed = max(
                0,
                (min(today, last) - first).days + 1
            )

            return {
                "month": month,
                **totals,
                "average_daily_spending": round(
                    total / days_elapsed, 2
                ) if days_elapsed else None,
                "highest_spending_category": (
                    breakdown[0]["category"]
                    if breakdown else None
                ),
                "category_breakdown": breakdown,
                "daily_spending": daily_spending
            }

    except Exception as e:
        return error(str(e))


# ===================== 11. SET MONTHLY BUDGET =====================

@mcp.tool()
async def set_budget(
    month: str,
    category: str,
    amount: float
):
    """Create or update a monthly category budget. Month: YYYY-MM."""

    try:
        month_range(month)
        validate_amount(amount)

        category = category.strip().casefold()

        if not category:
            return error("Category cannot be empty.")

        async with get_db() as conn:

            await conn.execute("""
                INSERT INTO budgets (month, category, amount)
                VALUES (?, ?, ?)
                ON CONFLICT(month, category)
                DO UPDATE SET amount = excluded.amount
            """, (month, category, amount))

            await conn.commit()

            return {
                "status": "success",
                "month": month,
                "category": category,
                "budget": amount,
                "message": "Monthly budget saved successfully."
            }

    except Exception as e:
        return error(str(e))


# ===================== 12. CHECK BUDGET STATUS =====================

@mcp.tool()
async def get_budget_status(month: str):
    """Check spending, remaining budgets and overspending alerts."""

    try:
        start_date, end_date = month_range(month)

        async with get_db() as conn:

            budgets = await fetch_all(conn, """
                SELECT
                    b.category,
                    b.amount AS budget,
                    ROUND(COALESCE(SUM(e.amount), 0), 2)
                        AS spent
                FROM budgets b
                LEFT JOIN expenses e
                    ON e.category = b.category COLLATE NOCASE
                    AND e.date BETWEEN ? AND ?
                WHERE b.month = ?
                GROUP BY b.id, b.category, b.amount
                ORDER BY b.category
            """, (start_date, end_date, month))

            for item in budgets:

                budget = item["budget"]
                spent = item["spent"]

                item["remaining"] = round(budget - spent, 2)

                item["percentage_used"] = round(
                    spent / budget * 100, 2
                )

                if spent > budget:
                    item["status"] = "OVER_BUDGET"

                elif spent >= budget:
                    item["status"] = "BUDGET_EXHAUSTED"

                elif spent >= budget * 0.8:
                    item["status"] = "NEAR_LIMIT"

                else:
                    item["status"] = "WITHIN_BUDGET"

            return {
                "month": month,
                "total_allocated_budget": round(
                    sum(b["budget"] for b in budgets), 2
                ),
                "total_spent_in_budgeted_categories": round(
                    sum(b["spent"] for b in budgets), 2
                ),
                "budgets": budgets
            }

    except Exception as e:
        return error(str(e))


# ===================== 13. DELETE BUDGET =====================

@mcp.tool()
async def delete_budget(
    month: str,
    category: str,
    confirm: bool = False
):
    """Remove a category budget after obtaining user confirmation."""

    try:
        month_range(month)
        category = category.strip().casefold()

        async with get_db() as conn:

            budget = await fetch_one(conn, """
                SELECT * FROM budgets
                WHERE month = ? AND category = ?
            """, (month, category))

            if not budget:
                return error("Budget not found.")

            if not confirm:
                return {
                    "status": "confirmation_required",
                    "budget": budget
                }

            cursor = await conn.execute("""
                DELETE FROM budgets
                WHERE month = ? AND category = ?
            """, (month, category))

            await conn.commit()

            if cursor.rowcount == 0:
                return error("Budget no longer exists.")

            return {
                "status": "success",
                "message": "Budget deleted successfully."
            }

    except Exception as e:
        return error(str(e))


# ===================== 14. COMPARE MONTHS =====================

@mcp.tool()
async def compare_months(
    first_month: str,
    second_month: str
):
    """Compare total and category-wise spending across two months."""

    try:
        start1, end1 = month_range(first_month)
        start2, end2 = month_range(second_month)

        async with get_db() as conn:

            query = """
                SELECT
                    LOWER(category) AS category,
                    ROUND(SUM(amount), 2) AS total
                FROM expenses
                WHERE date BETWEEN ? AND ?
                GROUP BY LOWER(category)
            """

            rows1 = await fetch_all(
                conn, query, (start1, end1)
            )

            rows2 = await fetch_all(
                conn, query, (start2, end2)
            )

            data1 = {
                row["category"]: row["total"]
                for row in rows1
            }

            data2 = {
                row["category"]: row["total"]
                for row in rows2
            }

            total1 = sum(data1.values())
            total2 = sum(data2.values())

            difference = total2 - total1

            percentage = (
                round(difference / total1 * 100, 2)
                if total1 else None
            )

            comparison = []

            for category in sorted(set(data1) | set(data2)):

                old = data1.get(category, 0)
                new = data2.get(category, 0)

                comparison.append({
                    "category": category,
                    "first_month": old,
                    "second_month": new,
                    "difference": round(new - old, 2)
                })

            return {
                "first_month": first_month,
                "second_month": second_month,
                "first_month_total": round(total1, 2),
                "second_month_total": round(total2, 2),
                "difference": round(difference, 2),
                "percentage_change": percentage,
                "trend": (
                    "INCREASED" if difference > 0
                    else "DECREASED" if difference < 0
                    else "UNCHANGED"
                ),
                "category_comparison": comparison
            }

    except Exception as e:
        return error(str(e))


# ===================== 15. GET CATEGORIES =====================

@mcp.tool()
def get_categories():
    """Retrieve available expense categories."""

    try:
        return load_categories()

    except Exception as e:
        return error(str(e))


# ===================== MCP RESOURCE =====================

@mcp.resource(
    "expense:///categories",
    mime_type="application/json"
)
def categories():
    """Provide expense categories as an MCP resource."""

    return json.dumps(load_categories(), indent=2)


# ===================== START SERVER =====================

if __name__ == "__main__":

    mcp.run(
        transport="http",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000"))
    )
