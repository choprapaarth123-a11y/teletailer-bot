import os
import sqlite3
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, ContextTypes,
    MessageHandler, CallbackQueryHandler, ConversationHandler, filters
)

# -------------------------
# Load Environment
# -------------------------
load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise ValueError("Please set TELEGRAM_BOT_TOKEN in .env file")

# -------------------------
# Database Setup
# -------------------------
conn = sqlite3.connect("c:/Teletailer/teletailer.db", check_same_thread=False)
cursor = conn.cursor()

# Inventory table
cursor.execute("""
CREATE TABLE IF NOT EXISTS inventory (
    item_name TEXT PRIMARY KEY,
    sale_price REAL,
    discount REAL,
    gst REAL
)
""")

# Orders table
cursor.execute("""
CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name TEXT DEFAULT 'Patient Name',
    total_amount REAL DEFAULT 0,
    status TEXT DEFAULT 'pending',
    basket_number INTEGER,
    picker_id INTEGER
)
""")

# Order items table
cursor.execute("""
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER,
    item_name TEXT,
    qty INTEGER,
    picked_qty INTEGER DEFAULT 0,
    FOREIGN KEY(order_id) REFERENCES orders(order_id)
)
""")
conn.commit()

# -------------------------
# Bot states
# -------------------------
SELECT_ITEM, SELECT_QTY, CONFIRM_ORDER = range(3)

# -------------------------
# Helper Functions
# -------------------------
def calculate_total(items):
    total = 0
    for name, qty in items:
        cursor.execute("SELECT sale_price, discount, gst FROM inventory WHERE item_name=?", (name,))
        row = cursor.fetchone()
        if row:
            price, discount, gst = row
            total += qty * price * (1 - discount/100) * (1 + gst/100)
    return round(total, 2)

def next_basket_number():
    cursor.execute("SELECT MAX(basket_number) FROM orders")
    last = cursor.fetchone()[0]
    return (last or 0) + 1

# -------------------------
# Bot Handlers
# -------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 Welcome to Teletailer Bot!\n\n"
        "Managers: /neworder\n"
        "Pickers: /next"
    )

# -------------------------
# Manager: Start new order
# -------------------------
async def new_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Enter Customer Name:")
    return SELECT_ITEM

# -------------------------
# Customer Name -> Item selection
# -------------------------
async def customer_name_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['customer_name'] = update.message.text
    # Fetch items from inventory for buttons
    cursor.execute("SELECT item_name FROM inventory")
    items = cursor.fetchall()
    keyboard = [[InlineKeyboardButton(name[0], callback_data=name[0])] for name in items]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("Select items for the order:", reply_markup=reply_markup)
    context.user_data['items'] = []
    return SELECT_QTY

# -------------------------
# Item selected -> quantity
# -------------------------
async def item_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data['current_item'] = query.data
    await query.edit_message_text(f"Enter quantity for {query.data}:")
    return CONFIRM_ORDER

# -------------------------
# Quantity input
# -------------------------
async def quantity_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        qty = int(update.message.text)
        item = context.user_data['current_item']
        context.user_data['items'].append((item, qty))
        await update.message.reply_text(
            f"Added {qty} x {item}\n"
            "Add another item or /done to finish order."
        )
        return SELECT_ITEM
    except:
        await update.message.reply_text("Invalid quantity. Enter an integer:")
        return CONFIRM_ORDER

# -------------------------
# Done adding items -> Save order
# -------------------------
async def done_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    customer = context.user_data.get('customer_name', 'Patient Name')
    items = context.user_data.get('items', [])
    if not items:
        await update.message.reply_text("No items added. Order cancelled.")
        return ConversationHandler.END
    total_amount = calculate_total(items)
    basket = next_basket_number()
    cursor.execute("""
        INSERT INTO orders(customer_name, total_amount, basket_number)
        VALUES (?, ?, ?)
    """, (customer, total_amount, basket))
    order_id = cursor.lastrowid
    for name, qty in items:
        cursor.execute("""
            INSERT INTO order_items(order_id, item_name, qty)
            VALUES (?, ?, ?)
        """, (order_id, name, qty))
    conn.commit()
    await update.message.reply_text(
        f"✅ Order created for {customer}\nBasket #{basket}\nTotal Amount: {total_amount}"
    )
    return ConversationHandler.END

# -------------------------
# Picker: Next item
# -------------------------
async def next_item(update: Update, context: ContextTypes.DEFAULT_TYPE):
    picker_id = update.message.from_user.id
    # Assign next pending order to idle picker
    cursor.execute("""
        SELECT order_id, basket_number FROM orders
        WHERE status='pending' AND (picker_id IS NULL OR picker_id=?)
        ORDER BY order_id LIMIT 1
    """, (picker_id,))
    order = cursor.fetchone()
    if not order:
        await update.message.reply_text("No pending orders! ✅")
        return
    order_id, basket = order
    cursor.execute("UPDATE orders SET picker_id=? WHERE order_id=?", (picker_id, order_id))
    cursor.execute("SELECT id, item_name, qty, picked_qty FROM order_items WHERE order_id=?", (order_id,))
    items = cursor.fetchall()
    for item_id, name, qty, picked in items:
        remaining = qty - picked
        if remaining > 0:
            keyboard = [[InlineKeyboardButton(f"Pick {name}", callback_data=f"picked_{item_id}")]]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await update.message.reply_text(f"Basket #{basket}: Pick {remaining} x {name}", reply_markup=reply_markup)
            return
    # All items picked
    cursor.execute("UPDATE orders SET status='completed' WHERE order_id=?", (order_id,))
    conn.commit()
    await update.message.reply_text(f"✅ Order #{order_id} completed!")

# -------------------------
# Picker clicked button
# -------------------------
async def button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    if data.startswith("picked_"):
        item_id = int(data.split("_")[1])
        cursor.execute("SELECT order_id, qty, picked_qty FROM order_items WHERE id=?", (item_id,))
        row = cursor.fetchone()
        if row:
            order_id, qty, picked_qty = row
            picked_qty += 1
            cursor.execute("UPDATE order_items SET picked_qty=? WHERE id=?", (picked_qty, item_id))
            conn.commit()
            await query.edit_message_text(text=f"✅ Picked 1 unit. Use /next for next item.")

# -------------------------
# Inventory view
# -------------------------
async def matrix(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cursor.execute("SELECT item_name, sale_price, discount, gst FROM inventory")
    items = cursor.fetchall()
    msg = "📦 Inventory:\n"
    for name, price, disc, gst in items:
        msg += f"{name}: Price {price}, Discount {disc}%, GST {gst}%\n"
    await update.message.reply_text(msg)

# -------------------------
# Recent orders
# -------------------------
async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cursor.execute("SELECT order_id, customer_name, status FROM orders ORDER BY order_id DESC LIMIT 5")
    orders = cursor.fetchall()
    msg = "📋 Recent Orders:\n"
    for oid, cname, status_val in orders:
        cursor.execute("SELECT item_name, qty, picked_qty FROM order_items WHERE order_id=?", (oid,))
        items = cursor.fetchall()
        items_str = ", ".join([f"{n} ({p}/{q})" for n,q,p in items])
        msg += f"Order #{oid} ({cname}): {status_val} | Items: {items_str}\n"
    await update.message.reply_text(msg)

# -------------------------
# Main Bot Setup
# -------------------------
def main():
    app = ApplicationBuilder().token(TOKEN).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("neworder", new_order)],
        states={
            SELECT_ITEM: [MessageHandler(filters.TEXT & ~filters.COMMAND, customer_name_input),
                          CallbackQueryHandler(item_selected)],
            SELECT_QTY: [MessageHandler(filters.TEXT & ~filters.COMMAND, quantity_input)],
            CONFIRM_ORDER: [MessageHandler(filters.TEXT & ~filters.COMMAND, quantity_input)],
        },
        fallbacks=[CommandHandler("done", done_order)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(conv_handler)
    app.add_handler(CommandHandler("next", next_item))
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(CommandHandler("matrix", matrix))
    app.add_handler(CommandHandler("status", status))

    print("🤖 Teletailer Bot is running...")
    app.run_polling()

if __name__ == "__main__":
    main()
