# mega_billiard_desktop.py
# Simple desktop app for "Mega Billiard Club" cashier
# Technologies: PySide6 (Qt for Python), SQLite (builtin)
# Features implemented:
# - Visual grid of tables (configurable count)
# - Start/Pause/Stop timer per table, live elapsed time
# - Hourly rate per table (can set global rate)
# - Product/bar module: add products, add to table (attached items)
# - Close table: calculates time cost + products, creates an HTML receipt saved to disk
# - Basic shift summary: total income for current run (not persistent shifts yet)

import sys
import os
import sqlite3
import time
import datetime
from PySide6 import QtCore, QtWidgets, QtGui

DB_FILE = os.path.join(os.path.dirname(__file__), 'mega_billiard.db')
RECEIPT_DIR = os.path.join(os.path.dirname(__file__), 'receipts')
if not os.path.exists(RECEIPT_DIR):
    os.makedirs(RECEIPT_DIR)

# -----------------
# Database helpers
# -----------------
class DB:
    def __init__(self, path=DB_FILE):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self._ensure_schema()

    def _ensure_schema(self):
        c = self.conn.cursor()
        c.execute('''
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                price REAL NOT NULL
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS tables (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                hourly_rate REAL DEFAULT 25000
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY,
                table_id INTEGER,
                start_ts INTEGER,
                end_ts INTEGER,
                closed INTEGER DEFAULT 0,
                FOREIGN KEY(table_id) REFERENCES tables(id)
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY,
                order_id INTEGER,
                product_id INTEGER,
                qty INTEGER,
                price REAL,
                FOREIGN KEY(order_id) REFERENCES orders(id),
                FOREIGN KEY(product_id) REFERENCES products(id)
            )
        ''')
        # default tables if empty
        c.execute('SELECT COUNT(*) as cnt FROM tables')
        if c.fetchone()['cnt'] == 0:
            for i in range(1, 9):
                c.execute('INSERT INTO tables(name, hourly_rate) VALUES (?, ?)', (f'Table {i}', 25000))
        self.conn.commit()

    def get_tables(self):
        c = self.conn.cursor()
        c.execute('SELECT * FROM tables')
        return c.fetchall()

    def get_products(self):
        c = self.conn.cursor()
        c.execute('SELECT * FROM products')
        return c.fetchall()

    def add_product(self, name, price):
        c = self.conn.cursor()
        c.execute('INSERT INTO products(name, price) VALUES (?, ?)', (name, price))
        self.conn.commit()
        return c.lastrowid

    def create_order(self, table_id):
        now = int(time.time())
        c = self.conn.cursor()
        c.execute('INSERT INTO orders(table_id, start_ts) VALUES (?, ?)', (table_id, now))
        self.conn.commit()
        return c.lastrowid

    def close_order(self, order_id):
        now = int(time.time())
        c = self.conn.cursor()
        c.execute('UPDATE orders SET end_ts=?, closed=1 WHERE id=?', (now, order_id))
        self.conn.commit()

    def add_order_item(self, order_id, product_id, qty, price):
        c = self.conn.cursor()
        c.execute('INSERT INTO order_items(order_id, product_id, qty, price) VALUES (?, ?, ?, ?)',
                  (order_id, product_id, qty, price))
        self.conn.commit()

    def get_order_items(self, order_id):
        c = self.conn.cursor()
        c.execute('SELECT oi.*, p.name as product_name FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id=?', (order_id,))
        return c.fetchall()

    def get_active_order(self, table_id):
        c = self.conn.cursor()
        c.execute('SELECT * FROM orders WHERE table_id=? AND closed=0 ORDER BY id DESC LIMIT 1', (table_id,))
        return c.fetchone()

    def get_order(self, order_id):
        c = self.conn.cursor()
        c.execute('SELECT * FROM orders WHERE id=?', (order_id,))
        return c.fetchone()

# -----------------
# Business logic
# -----------------
class TableState(QtCore.QObject):
    updated = QtCore.Signal()

    def __init__(self, table_row, db: DB):
        super().__init__()
        self.db = db
        self.id = table_row['id']
        self.name = table_row['name']
        self.hourly_rate = table_row['hourly_rate']
        self.order_id = None
        self.start_ts = None
        self.elapsed = 0
        self.timer = QtCore.QTimer()
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.load_active()

    def load_active(self):
        ord = self.db.get_active_order(self.id)
        if ord:
            self.order_id = ord['id']
            self.start_ts = ord['start_ts']
            self.elapsed = int(time.time()) - self.start_ts
            self.timer.start()
        else:
            self.order_id = None
            self.start_ts = None
            self.elapsed = 0
            self.timer.stop()
        self.updated.emit()

    def start(self):
        if self.order_id is None:
            self.order_id = self.db.create_order(self.id)
            self.start_ts = int(time.time())
            self.elapsed = 0
            self.timer.start()
            self.updated.emit()

    def pause(self):
        # pause simply stops the timer but doesn't close order
        if self.order_id:
            if self.timer.isActive():
                self.timer.stop()
            else:
                self.timer.start()
            self.updated.emit()

    def stop_and_close(self):
        if self.order_id:
            self.db.close_order(self.order_id)
            order = self.db.get_order(self.order_id)
            self.order_id = None
            self.start_ts = None
            self.elapsed = 0
            self.timer.stop()
            self.updated.emit()
            return order
        return None

    def _tick(self):
        if self.start_ts:
            self.elapsed = int(time.time()) - self.start_ts
            self.updated.emit()

    def current_time_cost(self):
        # cost based on elapsed seconds
        hours = self.elapsed / 3600.0
        return round(hours * self.hourly_rate)

# -----------------
# GUI
# -----------------
class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Mega Billiard Club - Cashier')
        self.resize(1000, 650)
        self.db = DB()
        self.table_states = {}
        self._build_ui()
        self._load_tables()
        self._load_products()
        self.shift_income = 0

    def _build_ui(self):
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        h = QtWidgets.QHBoxLayout(central)

        # Left: tables grid
        left = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left)
        left_layout.setContentsMargins(6,6,6,6)
        lbl = QtWidgets.QLabel('<b>Tables</b>')
        left_layout.addWidget(lbl)
        self.tables_grid = QtWidgets.QGridLayout()
        left_layout.addLayout(self.tables_grid)
        left_layout.addStretch()
        h.addWidget(left, 2)

        # Right: bar/products and order details
        right = QtWidgets.QWidget()
        right_layout = QtWidgets.QVBoxLayout(right)

        product_header = QtWidgets.QLabel('<b>Bar / Products</b>')
        right_layout.addWidget(product_header)

        self.products_list = QtWidgets.QListWidget()
        self.products_list.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        right_layout.addWidget(self.products_list, 3)

        prod_controls = QtWidgets.QHBoxLayout()
        self.prod_name = QtWidgets.QLineEdit()
        self.prod_name.setPlaceholderText('Product name')
        self.prod_price = QtWidgets.QLineEdit()
        self.prod_price.setPlaceholderText('Price')
        add_prod_btn = QtWidgets.QPushButton('Add product')
        add_prod_btn.clicked.connect(self._add_product)
        prod_controls.addWidget(self.prod_name)
        prod_controls.addWidget(self.prod_price)
        prod_controls.addWidget(add_prod_btn)
        right_layout.addLayout(prod_controls)

        right_layout.addWidget(QtWidgets.QLabel('<b>Selected table</b>'))
        self.selected_table_label = QtWidgets.QLabel('None')
        right_layout.addWidget(self.selected_table_label)

        order_controls = QtWidgets.QHBoxLayout()
        add_item_btn = QtWidgets.QPushButton('Add product to table')
        add_item_btn.clicked.connect(self._add_item_to_table)
        self.qty_spin = QtWidgets.QSpinBox(); self.qty_spin.setMinimum(1); self.qty_spin.setValue(1)
        order_controls.addWidget(QtWidgets.QLabel('Qty:'))
        order_controls.addWidget(self.qty_spin)
        order_controls.addWidget(add_item_btn)
        right_layout.addLayout(order_controls)

        right_layout.addWidget(QtWidgets.QLabel('<b>Table details</b>'))
        self.table_details = QtWidgets.QTextEdit()
        self.table_details.setReadOnly(True)
        right_layout.addWidget(self.table_details, 2)

        close_btn = QtWidgets.QPushButton('Close table and print receipt')
        close_btn.clicked.connect(self._close_table)
        right_layout.addWidget(close_btn)

        h.addWidget(right, 3)

        # bottom status
        self.statusBar().showMessage('Ready')

        # keep some state
        self.selected_table_state = None

    def _load_tables(self):
        tables = self.db.get_tables()
        # clear existing widgets
        for i in reversed(range(self.tables_grid.count())):
            w = self.tables_grid.itemAt(i).widget()
            if w: w.deleteLater()
        cols = 4
        row = 0; col = 0
        for t in tables:
            widget = self._make_table_widget(t)
            self.tables_grid.addWidget(widget, row, col)
            col += 1
            if col >= cols:
                col = 0; row += 1

    def _make_table_widget(self, table_row):
        box = QtWidgets.QGroupBox(table_row['name'])
        v = QtWidgets.QVBoxLayout(box)
        lbl_time = QtWidgets.QLabel('00:00:00')
        lbl_cost = QtWidgets.QLabel('Soat: {:,.0f}'.format(table_row['hourly_rate']))
        btn_start = QtWidgets.QPushButton('Start')
        btn_pause = QtWidgets.QPushButton('Pause')
        btn_stop = QtWidgets.QPushButton('Close')
        btn_select = QtWidgets.QPushButton('Select')
        layout_buttons = QtWidgets.QHBoxLayout()
        layout_buttons.addWidget(btn_start); layout_buttons.addWidget(btn_pause); layout_buttons.addWidget(btn_stop)
        v.addWidget(lbl_time)
        v.addWidget(lbl_cost)
        v.addLayout(layout_buttons)
        v.addWidget(btn_select)

        state = TableState(table_row, self.db)
        self.table_states[table_row['id']] = state

        def update_labels():
            s = state.elapsed
            hh = s//3600; mm = (s%3600)//60; ss = s%60
            lbl_time.setText(f'{hh:02d}:{mm:02d}:{ss:02d}')
            lbl_cost.setText(f'Cost: {state.current_time_cost():,d} so\'m')
            # highlight if active
            if state.order_id:
                box.setStyleSheet('QGroupBox { background: #e6ffe6; }')
            else:
                box.setStyleSheet('')
            # if selected
            if self.selected_table_state == state:
                box.setStyleSheet('QGroupBox { border: 2px solid #0077cc; }')

        state.updated.connect(update_labels)
        update_labels()

        btn_start.clicked.connect(lambda: (state.start(), self.statusBar().showMessage(f'Started {state.name}')))
        btn_pause.clicked.connect(lambda: (state.pause(), self.statusBar().showMessage(f'Toggled pause {state.name}')))
        btn_stop.clicked.connect(lambda: (self._confirm_close(state)))
        btn_select.clicked.connect(lambda: self._select_table(state))

        return box

    def _load_products(self):
        self.products_list.clear()
        for p in self.db.get_products():
            item = QtWidgets.QListWidgetItem(f"{p['name']} — {p['price']:,}")
            item.setData(QtCore.Qt.UserRole, p)
            self.products_list.addItem(item)

    def _add_product(self):
        name = self.prod_name.text().strip()
        try:
            price = float(self.prod_price.text().strip())
        except:
            QtWidgets.QMessageBox.warning(self, 'Invalid', 'Enter a valid price')
            return
        if not name:
            QtWidgets.QMessageBox.warning(self, 'Invalid', 'Enter a name')
            return
        self.db.add_product(name, price)
        self.prod_name.clear(); self.prod_price.clear()
        self._load_products()
        self.statusBar().showMessage(f'Product {name} added')

    def _select_table(self, state: TableState):
        self.selected_table_state = state
        self.selected_table_label.setText(state.name)
        self._render_table_details()
        # refresh table widgets (to show selection border)
        self._load_tables()

    def _render_table_details(self):
        s = self.selected_table_state
        if s is None:
            self.table_details.setPlainText('None')
            return
        lines = []
        lines.append(f'Table: {s.name}')
        if s.order_id:
            lines.append(f'Started: {datetime.datetime.fromtimestamp(s.start_ts)}')
            lines.append(f'Elapsed: {s.elapsed//3600:02d}:{(s.elapsed%3600)//60:02d}:{s.elapsed%60:02d}')
            lines.append(f'Current time cost: {s.current_time_cost():,d} so\'m')
            items = self.db.get_order_items(s.order_id)
            if items:
                lines.append('\nItems:')
                total_items = 0
                for it in items:
                    lines.append(f" - {it['product_name']} x{it['qty']} = {int(it['price']*it['qty']):,d}")
                    total_items += int(it['price']*it['qty'])
                lines.append(f'Items total: {total_items:,d} so\'m')
            else:
                lines.append('\nNo items')
            total = s.current_time_cost() + (sum(int(it['price']*it['qty']) for it in items) if items else 0)
            lines.append(f'\nTOTAL (so far): {total:,d} so\'m')
        else:
            lines.append('Table is closed')
        self.table_details.setPlainText('\n'.join(lines))

    def _add_item_to_table(self):
        state = self.selected_table_state
        if not state:
            QtWidgets.QMessageBox.warning(self, 'No table', 'Select a table first')
            return
        if not state.order_id:
            QtWidgets.QMessageBox.warning(self, 'Not open', 'Table must be started before adding items')
            return
        item = self.products_list.currentItem()
        if not item:
            QtWidgets.QMessageBox.warning(self, 'No product', 'Select a product')
            return
        p = item.data(QtCore.Qt.UserRole)
        qty = self.qty_spin.value()
        self.db.add_order_item(state.order_id, p['id'], qty, p['price'])
        self.statusBar().showMessage(f'Added {p["name"]} x{qty} to {state.name}')
        self._render_table_details()

    def _confirm_close(self, state: TableState):
        if not state.order_id:
            QtWidgets.QMessageBox.information(self, 'Not open', 'Table already closed')
            return
        reply = QtWidgets.QMessageBox.question(self, 'Close table', f'Close {state.name} and print receipt?')
        if reply == QtWidgets.QMessageBox.Yes:
            self._close_table_for_state(state)

    def _close_table(self):
        state = self.selected_table_state
        if not state:
            QtWidgets.QMessageBox.warning(self, 'No table', 'Select a table to close')
            return
        if not state.order_id:
            QtWidgets.QMessageBox.information(self, 'Not open', 'Selected table is already closed')
            return
        self._close_table_for_state(state)

    def _close_table_for_state(self, state: TableState):
        # calculate totals, generate receipt
        items = self.db.get_order_items(state.order_id)
        time_cost = state.current_time_cost()
        items_total = sum(int(it['price']*it['qty']) for it in items) if items else 0
        total = time_cost + items_total
        order = self.db.get_order(state.order_id)
        # close in DB
        self.db.close_order(state.order_id)
        # create receipt
        now = datetime.datetime.now()
        filename = f"receipt_table{state.id}_{now.strftime('%Y%m%d_%H%M%S')}.html"
        path = os.path.join(RECEIPT_DIR, filename)
        self._generate_receipt(path, state, order, items, time_cost, items_total, total)
        # update state
        state.load_active()
        self._render_table_details()
        self._load_tables()
        self.statusBar().showMessage(f'Table {state.name} closed. Receipt saved: {path}')
        # accumulate shift income
        self.shift_income += total

    def _generate_receipt(self, path, state, order, items, time_cost, items_total, total):
        start = datetime.datetime.fromtimestamp(order['start_ts']) if order else None
        end = datetime.datetime.fromtimestamp(order['end_ts']) if order and order['end_ts'] else datetime.datetime.now()
        html = f"""
        <html><head><meta charset='utf-8'><title>Receipt</title></head><body>
        <h2>Mega Billiard Club</h2>
        <p><b>Table:</b> {state.name}</p>
        <p><b>Start:</b> {start}</p>
        <p><b>End:</b> {end}</p>
        <hr>
        <p><b>Time cost:</b> {time_cost:,d} so'm</p>
        <p><b>Items:</b></p>
        <ul>
        """
        for it in items:
            html += f"<li>{it['product_name']} x{it['qty']} = {int(it['price']*it['qty']):,d} so'm</li>\n"
        html += f"</ul>\n<p><b>Items total:</b> {items_total:,d} so'm</p>\n<hr>\n<h3>TOTAL: {total:,d} so'm</h3>\n"
        html += f"<p>Generated: {datetime.datetime.now()}</p>\n</body></html>"
        with open(path, 'w', encoding='utf-8') as f:
            f.write(html)

# -----------------
# Run
# -----------------
if __name__ == '__main__':
    app = QtWidgets.QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
