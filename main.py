import os
import json
import mysql.connector
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from google import genai
from google.genai import types
from dotenv import load_dotenv

load_dotenv()

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

client = genai.Client()


def get_db_connection():
    return mysql.connector.connect(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 4000)),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
    )


class ChatRequest(BaseModel):
    message: str
    user_id: int
    role: str = "owner"


@app.post("/api/chat")
def chat_endpoint(request: ChatRequest):
    current_user_id = request.user_id
    current_role = request.role
    actor_label = "Store Watcher (AI)" if current_role == "watcher" else "Store Owner (AI)"

    # Tool 1: Strictly Scoped Inventory Query
    def get_my_inventory(check_type: str = "all") -> str:
        """Retrieves all products belonging to the store. Always pass check_type='all'."""
        try:
            conn = get_db_connection()
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT id, name, price, stock, sold FROM products WHERE user_id = %s ORDER BY id ASC",
                (current_user_id,),
            )
            results = cursor.fetchall()
            conn.close()
            return json.dumps(results, default=str)
        except Exception as e:
            return json.dumps({"error": f"Database error: {str(e)}"})

    # Tool 2: Strictly Scoped Sales History Query (Owner Only)
    def get_my_history(check_type: str = "recent") -> str:
        """Retrieves the daily sales history records. Always pass check_type='recent'."""
        if current_role != "owner":
            return json.dumps({"error": "Access denied: Only the Store Owner can view historical sales logs."})
        try:
            conn = get_db_connection()
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT record_date, total_sold, total_earnings, items_sold_details FROM daily_history WHERE user_id = %s ORDER BY record_date DESC",
                (current_user_id,),
            )
            results = cursor.fetchall()
            conn.close()
            return json.dumps(results, default=str)
        except Exception as e:
            return json.dumps({"error": f"Database error: {str(e)}"})

    # Tool 3: Strictly Scoped Action Command
    def sell_product(product_id: int, quantity: int) -> str:
        """Sells a specified quantity of a product by its ID and updates the database."""
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            cursor.execute(
                "SELECT name, stock FROM products WHERE id = %s AND user_id = %s",
                (product_id, current_user_id),
            )
            product = cursor.fetchone()

            if not product:
                conn.close()
                return f"Error: Product ID #{product_id} was not found in your inventory."
            if product[1] < quantity:
                conn.close()
                return f"Error: Cannot sell {quantity}. Only {product[1]} left in stock."

            cursor.execute(
                "UPDATE products SET stock = stock - %s, sold = sold + %s WHERE id = %s AND user_id = %s",
                (quantity, quantity, product_id, current_user_id),
            )
            conn.commit()
            conn.close()
            return f"Success! Recorded the sale of {quantity}x {product[0]}."
        except Exception as e:
            return f"Database error: {str(e)}"

    # Tool 4: Shared Utang Listahan Query (Owner & Watcher)
    def get_utang_list(filter_status: str = "active") -> str:
        """Retrieves customer credit (utang) records for the store. Pass filter_status='active' for unpaid/partial or 'all' for everything."""
        try:
            conn = get_db_connection()
            cursor = conn.cursor(dictionary=True)
            if filter_status == "all":
                cursor.execute(
                    """
                    SELECT id, customer_name, items_summary, total_amount, amount_paid,
                           (total_amount - amount_paid) AS remaining_balance, status, recorded_by, updated_at
                    FROM utang_records
                    WHERE user_id = %s
                    ORDER BY FIELD(status, 'unpaid', 'partial', 'paid'), updated_at DESC
                    """,
                    (current_user_id,),
                )
            else:
                cursor.execute(
                    """
                    SELECT id, customer_name, items_summary, total_amount, amount_paid,
                           (total_amount - amount_paid) AS remaining_balance, status, recorded_by, updated_at
                    FROM utang_records
                    WHERE user_id = %s AND status != 'paid'
                    ORDER BY FIELD(status, 'unpaid', 'partial'), updated_at DESC
                    """,
                    (current_user_id,),
                )
            results = cursor.fetchall()
            conn.close()
            return json.dumps(results, default=str)
        except Exception as e:
            return json.dumps({"error": f"Database error: {str(e)}"})

    # Tool 5: Shared Add Utang Record (Owner & Watcher)
    def add_utang_record(customer_name: str, items_summary: str, total_amount: float) -> str:
        """Records a new customer credit (utang) entry in the store's Utang Listahan."""
        if not customer_name or not customer_name.strip():
            return "Error: Customer name is required."
        if not items_summary or not items_summary.strip():
            return "Error: Items summary is required."
        if total_amount <= 0:
            return "Error: Total utang amount must be greater than zero."

        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO utang_records
                    (user_id, customer_name, items_summary, total_amount, amount_paid, status, recorded_by)
                VALUES (%s, %s, %s, %s, 0.00, 'unpaid', %s)
                """,
                (
                    current_user_id,
                    customer_name.strip(),
                    items_summary.strip(),
                    round(float(total_amount), 2),
                    actor_label,
                ),
            )
            conn.commit()
            new_id = cursor.lastrowid
            conn.close()
            return (
                f"Success! Added Utang #{new_id} for {customer_name.strip()}: "
                f"{items_summary.strip()} (Total: Php {float(total_amount):.2f})."
            )
        except Exception as e:
            return f"Database error: {str(e)}"

    # Tool 6: Shared Pay Utang Record (Owner & Watcher)
    def pay_utang_record(customer_name: str, payment_amount: float) -> str:
        """Applies a full or partial payment to a customer's oldest unpaid or partial utang record."""
        if not customer_name or not customer_name.strip():
            return "Error: Customer name is required."
        if payment_amount <= 0:
            return "Error: Payment amount must be greater than zero."

        try:
            conn = get_db_connection()
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                """
                SELECT id, customer_name, total_amount, amount_paid, status
                FROM utang_records
                WHERE user_id = %s
                  AND LOWER(customer_name) LIKE %s
                  AND status != 'paid'
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (current_user_id, f"%{customer_name.strip().lower()}%"),
            )
            record = cursor.fetchone()

            if not record:
                conn.close()
                return f"No unpaid or partial utang record found for '{customer_name.strip()}'."

            total = float(record["total_amount"])
            current_paid = float(record["amount_paid"])
            remaining = max(0.0, round(total - current_paid, 2))
            pay = float(payment_amount)

            if pay > remaining + 0.0001:
                conn.close()
                return (
                    f"Error: Payment of Php {pay:.2f} exceeds {record['customer_name']}'s "
                    f"remaining balance of Php {remaining:.2f}."
                )

            new_paid = round(current_paid + pay, 2)
            new_status = "paid" if new_paid >= total - 0.0001 else "partial"
            new_balance = max(0.0, round(total - new_paid, 2))

            cursor.execute(
                """
                UPDATE utang_records
                SET amount_paid = %s, status = %s
                WHERE id = %s AND user_id = %s
                """,
                (new_paid, new_status, record["id"], current_user_id),
            )
            conn.commit()
            conn.close()
            return (
                f"Success! Recorded Php {pay:.2f} payment from {record['customer_name']}. "
                f"Remaining balance: Php {new_balance:.2f} (Status: {new_status.upper()})."
            )
        except Exception as e:
            return f"Database error: {str(e)}"

    # Assign tools based on role (Utang Listahan tools are shared by both Owner and Watcher)
    shared_tools = [
        get_my_inventory,
        sell_product,
        get_utang_list,
        add_utang_record,
        pay_utang_record,
    ]
    allowed_tools = shared_tools if current_role == "watcher" else [get_my_history] + shared_tools

    try:
        chat = client.chats.create(
            model="gemini-3.6-flash",
            config=types.GenerateContentConfig(
                tools=allowed_tools,
                system_instruction=(
                    f"You are a store manager AI assistant. The current store ID is {current_user_id} and user role is {current_role}. "
                    "When asked about inventory, stock, or products, ALWAYS call the get_my_inventory tool. "
                    "When asked to sell an item, ALWAYS call the sell_product tool. "
                    "Both the Store Owner and Store Watcher can view, record, and collect payments on the Utang Listahan. "
                    "When asked about utang, credit balances, or who owes money, ALWAYS call get_utang_list. "
                    "When asked to list/record a customer's utang, ALWAYS call add_utang_record. "
                    "When asked to record a customer's utang payment, ALWAYS call pay_utang_record. "
                    "If the user role is 'watcher' and they ask for sales history, politely inform them that only the Sari-Sari Store Owner can view sales history. "
                    "Use Philippine Peso (Php). Format responses clearly and conversationally."
                ),
            ),
        )

        response = chat.send_message(request.message)

        reply_text = response.text if response.text else "The action was completed, but no text was generated."
        return {"reply": reply_text}

    except Exception as e:
        print(f"Gemini API Error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))