"""Generate a large (~0.5 million sales lines) version of the BrightMart dataset (Task 42, ADR 0038).

Brief, "Dataset": "a generator script that produces a large version of the same data: the same five sources,
columns and folder layout, at about 0.5 million sales lines. It must be repeatable: the same inputs always
produce identical files. The large data must contain the same kinds of data-quality problems as the
provided dataset, in similar proportions."

    python scripts/generate_large_dataset.py --out C:\\RetailLab\\data_large --sales-lines 500000 --seed 42

What it writes, under <out>\\Landing\\<source>\\yyyy\\mm\\dd\\ (the same 28 files, names and calendar as the
provided data: Day 0 = 2026-11-27, then seven daily drops to 2026-12-04):

  store_master   stores_YYYYMMDD.csv          Day 0, and day 3 with a new store and a renamed one
  erp_products   products_YYYYMMDD.xlsx       Day 0, and day 2 (new products, price and category changes)
  crm_customers  customers_YYYYMMDD.json      FULL on Day 0, then a DELTA every day
  pos_sales      sales_history_20231129_20261127.csv on Day 0 (--sales-lines rows), then sales_YYYYMMDD.csv
  returns        returns_history_20261127.json on Day 0 (one year), then returns_YYYYMMDD.json

Everything else is scaled from the provided data by f = --sales-lines / 168,831 (its history file): stores,
products, customers, daily files, returns. The data-quality problems are injected at the rates measured on
the provided data (DQ_RATES below, with the counts they come from; Docs/data_profile.md).

Repeatable: one random.Random(seed) drives everything, in a fixed order; nothing reads the clock; floats are
written with a fixed format; lists, never sets, decide an order; the xlsx zip entries get a fixed date. Same
--sales-lines and --seed => byte-identical files (tests/unit/test_generate_large_dataset.py).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import sys
import zipfile
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path

DAY0 = date(2026, 11, 27)
DAILY = [DAY0 + timedelta(days=d) for d in range(1, 8)]  # 2026-11-28 .. 2026-12-04
HISTORY_START = date(2023, 11, 29)  # three years of sales history
RETURNS_START = date(2025, 11, 29)  # one year of returns history
STORE_CHANGE_DAY = DAY0 + timedelta(days=3)  # 30 Nov: a new store and a rename
PRODUCT_CHANGE_DAY = DAY0 + timedelta(days=2)  # 29 Nov: new products, price and category changes
REAL_HISTORY_LINES = 168_831  # the provided history file: the scale factor's base

# Data-quality problems and their rates, measured on the provided data (counts in the comments; history file =
# 168,831 lines, daily files = 1,633 lines, returns history = 2,786, CRM FULL = 2,501, products = 146).
DQ_RATES = {
    # pos_sales, per line
    "sales_exact_duplicate": 1_671 / 168_831,  # whole row repeated
    "sales_walk_in": 25_013 / 168_831,  # empty customer_id (kept: walk-in sale)
    "sales_quantity_missing": 576 / 168_831,
    "sales_quantity_negative": 318 / 168_831,  # -1
    "sales_price_missing": 351 / 168_831,
    "sales_price_dollar": 4_991 / 168_831,  # $12.50
    "sales_date_dmy": 5_127 / 168_831,  # 28/11/2026 (valid)
    "sales_date_ymd": 3_279 / 168_831,  # 20261128 (valid)
    "sales_date_two_digit": 140 / 168_831,  # 12-03-26 (rejected)
    "sales_date_na": 133 / 168_831,  # N/A (rejected)
    "sales_date_empty": 132 / 168_831,  # empty (rejected: date missing)
    "sales_date_impossible": 269 / 168_831,  # 2026-02-30, 31/31/2026 (rejected)
    "sales_store_messy": 6_432 / 168_831,  # ' STR004 ', str012, Str010 (cleaned)
    "sales_late_order": 102 / 1_633,  # daily: order date 1-5 days before the landing date
    "sales_store_orphan": 2 / 1_633,  # daily: STR099
    "sales_product_orphan": 4 / 1_633,  # daily: SKU-99999, SKU-12345, SKU-00000
    "sales_corrections": 5 / 168_831,  # lines of earlier days re-sent changed on 1 Dec (per history line)
    "sales_customer_before_crm": 5 / 168_831,  # new customers who buy the day before their CRM delta
    # returns
    "returns_history_per_line": 2_786 / 168_831,
    "returns_daily_per_line": 594 / 168_831,  # per history line, spread over the 7 days
    "returns_history_exceeds": 5 / 2_786,  # more units returned than sold
    # a line returned again, over what was sold: 22 of 594 injected; with the lines that random picks return
    # twice, the pipeline counts RETURN_QTY_EXCEEDS_SOLD about 61 times, as in the provided data
    "returns_daily_second_return": 22 / 594,
    "returns_short_id": 21 / 594,  # RT202611289001 (one digit shorter)
    "returns_yesterday": 7 / 594,  # return_date 'yesterday' (rejected)
    "returns_orphan": 7 / 594,  # SO99999999 (rejected)
    "returns_reason_null": 7 / 594,  # on the same rows as 'yesterday', as in the provided data
    "returns_late_order": 3 / 594,  # the returned sale arrives in the next day's sales file
    "returns_reason_messy": 556 / 2_786,  # damaged, ' Damaged ', WRONG ITEM (cleaned)
    # crm_customers
    "customer_duplicate": 1 / 2_501,  # the same customer twice in the FULL file
    "customer_email_upper": 144 / 2_501,
    "customer_city_null": 61 / 2_768,  # warning, still loaded
    "customer_state_messy": 185 / 2_501,  # or, Mn, ' OR '
    "customer_tier_messy": 266 / 2_501,  # BRONZE, bronze, ' Bronze '
    # erp_products
    "product_duplicate": 1 / 146,
    "product_sku_messy": 6 / 146,  # sku-10012, ' SKU-10108 ', Sku-10131
    "product_price_dollar": 11 / 146,
    "product_category_orphan": 1 / 146,  # XXX (rejected)
    # store_master
    "store_state_messy": 4 / 12,  # ny, Wa, Or, ' MN '
    "store_region_spaces": 2 / 12,  # ' East '
    "store_date_dmy": 3 / 12,  # 19/10/2021
}

CATEGORIES = [
    (
        "BEV",
        "Beverages",
        "Grocery",
        ["Cola", "Sparkling Water", "Orange Juice", "Cold Brew", "Green Tea"],
        (1, 9),
    ),
    (
        "SNK",
        "Snacks",
        "Grocery",
        ["Tortilla Chips", "Pretzels", "Trail Mix", "Granola Bar", "Popcorn"],
        (1, 8),
    ),
    ("DAI", "Dairy", "Fresh", ["Whole Milk", "Greek Yogurt", "Cheddar", "Oat Milk", "Cream Cheese"], (1, 8)),
    ("BAK", "Bakery", "Fresh", ["Sourdough", "Bagels", "Croissants", "Muffins", "Rye Bread"], (2, 10)),
    (
        "PRD",
        "Produce",
        "Fresh",
        ["Bananas", "Avocados", "Spinach", "Apples", "Tomatoes", "Blueberries"],
        (0.8, 6),
    ),
    ("HHC", "Household Care", "Home", ["Dish Soap", "Laundry Pods", "Paper Towels", "Trash Bags"], (4, 24)),
    ("PCR", "Personal Care", "Health & Beauty", ["Shampoo", "Toothpaste", "Body Wash", "Sunscreen"], (3, 26)),
    ("ELE", "Small Electronics", "General Merchandise", ["USB-C Cable", "Earbuds", "Power Bank"], (15, 140)),
]
BRANDS = ["Kiwa", "Northfield", "Urban Basics", "Crestline", "Silverleaf", "Harvest Lane", "Bluepeak"]
SIZES = ["Small", "Regular", "Large", "Family Size", "2-Pack", "6-Pack"]
# (city, state, region): the provided 12 stores first, then more for a larger chain
CITIES = [
    ("Minneapolis", "MN", "North"), ("Milwaukee", "WI", "North"), ("Detroit", "MI", "North"),
    ("Austin", "TX", "South"), ("Atlanta", "GA", "South"), ("Orlando", "FL", "South"),
    ("Albany", "NY", "East"), ("Boston", "MA", "East"), ("Pittsburgh", "PA", "East"),
    ("Sacramento", "CA", "West"), ("Seattle", "WA", "West"), ("Portland", "OR", "West"),
    ("Chicago", "IL", "North"), ("Columbus", "OH", "North"), ("Indianapolis", "IN", "North"),
    ("Madison", "WI", "North"), ("Cleveland", "OH", "North"), ("Des Moines", "IA", "North"),
    ("Dallas", "TX", "South"), ("Houston", "TX", "South"), ("Nashville", "TN", "South"),
    ("Charlotte", "NC", "South"), ("Tampa", "FL", "South"), ("New Orleans", "LA", "South"),
    ("Philadelphia", "PA", "East"), ("Baltimore", "MD", "East"), ("Hartford", "CT", "East"),
    ("Providence", "RI", "East"), ("Newark", "NJ", "East"), ("Buffalo", "NY", "East"),
    ("San Diego", "CA", "West"), ("Phoenix", "AZ", "West"), ("Salt Lake City", "UT", "West"),
    ("Las Vegas", "NV", "West"), ("Boise", "ID", "West"), ("Spokane", "WA", "West"),
    ("Kansas City", "MO", "North"), ("Omaha", "NE", "North"), ("Richmond", "VA", "East"),
    ("Raleigh", "NC", "South"), ("Albuquerque", "NM", "West"), ("Tucson", "AZ", "West"),
]  # fmt: skip
NEW_STORE_CITY = ("Denver", "CO", "West")  # opens on day 3, as in the provided data
FIRST_NAMES = [
    "Kelli", "Jennifer", "Lindsey", "Michael", "David", "Sarah", "James", "Maria", "Robert", "Linda",
    "Daniel", "Emily", "Joseph", "Ashley", "Thomas", "Jessica", "Charles", "Amanda", "Matthew", "Laura",
    "Anthony", "Megan", "Mark", "Rachel", "Steven", "Nicole", "Paul", "Hannah", "Andrew", "Olivia",
]  # fmt: skip
LAST_NAMES = [
    "Jones", "Ruiz", "Lee", "Smith", "Johnson", "Brown", "Garcia", "Miller", "Davis", "Wilson",
    "Moore", "Taylor", "Anderson", "Thomas", "Jackson", "White", "Harris", "Martin", "Thompson", "Clark",
    "Lewis", "Walker", "Hall", "Allen", "Young", "King", "Wright", "Scott", "Green", "Baker",
]  # fmt: skip
DOMAINS = ["gmail.com", "yahoo.com", "hotmail.com"]
TIERS = [("Bronze", 0.54), ("Silver", 0.28), ("Gold", 0.13), ("Platinum", 0.05)]
PAYMENTS = [  # spelling -> share of lines, measured (16 spellings for 4 values)
    ("Card", 85_675), ("Mobile Wallet", 34_409), ("Cash", 28_257), ("Gift Card", 7_836),
    (" Card ", 2_334), ("CARD", 2_285), ("card", 2_256), ("mobile wallet", 995), ("MOBILE WALLET", 949),
    (" Mobile Wallet ", 919), ("cash", 784), ("CASH", 777), (" Cash ", 734), ("gift card", 222),
    (" Gift Card ", 201), ("GIFT CARD", 198),
]  # fmt: skip
DISCOUNTS = [("0.00", 100_303), ("", 43_113), ("0.05", 16_864), ("0.10", 8_551)]
QUANTITIES = [(1, 101_092), (2, 36_898), (3, 16_639), (4, 8_284), (6, 5_024)]
LINES_PER_ORDER = [(1, 25_948), (2, 21_972), (3, 13_686), (4, 7_507), (5, 5_265), (6, 250), (7, 4)]
REASONS = ["Expired", "Damaged", "Wrong item", "Changed mind", "Not as described"]
RETURN_QUANTITIES = [(1, 2_095), (2, 500), (3, 125), (4, 47), (5, 7), (6, 12)]
IS_ACTIVE_YES = ["TRUE", "Y", "y", "1", "Yes"]
IS_ACTIVE_NO = ["0", "N"]
DAILY_SALES = [286, 245, 149, 198, 179, 242, 334]  # lines per daily file in the provided data
DAILY_CRM = [42, 32, 44, 38, 35, 41, 35]  # customers per DELTA
CRM_NEW_SHARE = 92 / 267  # of the delta records, new customers (the rest: changes)
ORPHAN_STORE = "STR099"
ORPHAN_SKUS = ["SKU-99999", "SKU-12345", "SKU-00000"]
ORPHAN_ORDER = "SO99999999"
XLSX_DATE = (1980, 1, 1, 0, 0, 0)  # every xlsx zip entry: no clock in the file
SALES_COLUMNS = [
    "order_id", "line_number", "order_date", "store_code", "customer_id",
    "product_sku", "quantity", "unit_price", "discount_pct", "payment_method",
]  # fmt: skip


# --- the clean model ----------------------------------------------------------------------------------------


@dataclass
class Store:
    code: str
    name: str
    city: str
    state: str
    region: str
    open_date: date
    weight: float


@dataclass
class Product:
    sku: str
    name: str
    category: str
    unit_cost: float
    list_price: float
    active: bool = True


@dataclass
class Customer:
    customer_id: str
    first: str
    last: str
    email: str
    phone: str
    city: str
    state: str
    tier: str
    updated_at: datetime


@dataclass
class Line:
    order_id: str
    line_number: int
    order_date: date
    store: str
    customer: str  # '' = walk-in
    sku: str
    quantity: int
    price: float
    discount: str
    payment: str
    row: list[str] = field(default_factory=list)  # the line as written, problems included


class Generator:
    """Builds the clean model, then writes each file with its problems. Only self.rng decides anything."""

    def __init__(self, sales_lines: int, seed: int):
        self.rng = random.Random(seed)
        self.sales_lines = sales_lines
        self.f = sales_lines / REAL_HISTORY_LINES
        self.next_order = 1
        self.returned: dict[tuple[str, int], int] = {}  # sale line -> units returned so far

    # helpers ------------------------------------------------------------------------------------------------

    def scaled(self, real: float, minimum: int = 0) -> int:
        """A count of the provided data, scaled to this size (rounded, at least `minimum`)."""
        return max(minimum, round(real * self.f))

    def count(self, rate_name: str, base: int, minimum: int = 0) -> int:
        return max(minimum, round(DQ_RATES[rate_name] * base))

    def pick(self, pairs):
        values, weights = zip(*pairs, strict=True)
        return self.rng.choices(values, weights)[0]

    def chance(self, rate_name: str) -> bool:
        return self.rng.random() < DQ_RATES[rate_name]

    @staticmethod
    def messy_case(value: str, rng: random.Random) -> str:
        """str012, Str010, ' STR004 ': one of the provided spellings of a code."""
        return rng.choice([value.lower(), value.capitalize(), f" {value} "])

    # the model ----------------------------------------------------------------------------------------------

    def build(self) -> None:
        rng = self.rng
        n_stores = max(12, min(len(CITIES), self.scaled(12)))
        self.stores = [
            Store(
                f"STR{i + 1:03d}",
                f"BrightMart {city}",
                city,
                state,
                region,
                date(2014, 1, 1) + timedelta(days=rng.randrange(0, 365 * 9)),
                rng.uniform(0.5, 1.6),
            )
            for i, (city, state, region) in enumerate(CITIES[:n_stores])
        ]
        city, state, region = NEW_STORE_CITY
        self.new_store = Store(f"STR{n_stores + 1:03d}", f"BrightMart {city}", city, state, region,
                               STORE_CHANGE_DAY, 1.0)  # fmt: skip
        self.renamed = rng.choice(self.stores[:12]).code

        n_products = max(146, self.scaled(146))
        self.products = []
        for i in range(n_products):
            code, _, _, items, (low, high) = CATEGORIES[i * len(CATEGORIES) // n_products]
            price = round(rng.uniform(low, high), 2)
            name = f"{rng.choice(BRANDS)} {rng.choice(items)} {rng.choice(SIZES)}"
            self.products.append(
                Product(f"SKU-{10001 + i}", name, code, round(price * rng.uniform(0.5, 0.7), 2), price)
            )
        self.sku_weights = [rng.uniform(0.3, 1.7) for _ in self.products]

        n_customers = max(2500, self.scaled(2500))
        self.customers = [self.new_customer(i + 1, None) for i in range(n_customers)]
        self.next_customer = n_customers + 1

    def new_customer(self, number: int, day: date | None) -> Customer:
        rng = self.rng
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        city, state, _ = rng.choice(CITIES[:12])
        if day is None:  # in the FULL extract: last changed some time in the past
            updated = datetime(2023, 11, 29, 8) + timedelta(seconds=rng.randrange(0, 900 * 86_400))
        else:
            updated = datetime.combine(day, datetime.min.time()) + timedelta(
                seconds=rng.randrange(28_800, 86_000)
            )
        return Customer(
            f"C{number:06d}", first, last,
            f"{first.lower()}.{last.lower()}{rng.randrange(100, 1000)}@{rng.choice(DOMAINS)}",
            f"({rng.randrange(200, 1000)}) {rng.randrange(200, 1000)}-{rng.randrange(0, 10_000):04d}",
            city, state, self.pick(TIERS), updated,
        )  # fmt: skip

    def new_order_lines(self, day: date, stores: list[Store], customers: list[str]) -> list[Line]:
        rng = self.rng
        order_id = f"SO{self.next_order:08d}"
        self.next_order += 1
        store = rng.choices(stores, [s.weight for s in stores])[0].code
        customer = "" if self.chance("sales_walk_in") else rng.choice(customers)
        payment = self.pick(PAYMENTS)
        n = self.pick(LINES_PER_ORDER)
        lines = []
        for number, product in enumerate(rng.choices(self.products, self.sku_weights, k=n), start=1):
            lines.append(
                Line(
                    order_id,
                    number,
                    day,
                    store,
                    customer,
                    product.sku,
                    self.pick(QUANTITIES),
                    product.list_price,
                    self.pick(DISCOUNTS),
                    payment,
                )  # fmt: skip
            )
        return lines

    # the problems in a sale line ----------------------------------------------------------------------------

    def date_text(self, d: date) -> str:
        r, rates, acc = self.rng.random(), DQ_RATES, 0.0
        for name, text in (
            ("sales_date_dmy", f"{d:%d/%m/%Y}"),
            ("sales_date_ymd", f"{d:%Y%m%d}"),
            ("sales_date_two_digit", f"{d:%m-%d-%y}"),
            ("sales_date_na", "N/A"),
            ("sales_date_empty", ""),
            ("sales_date_impossible", self.rng.choice(["2026-02-30", "31/31/2026"])),
        ):
            acc += rates[name]
            if r < acc:
                return text
        return d.isoformat()

    def write_line(self, line: Line) -> list[str]:
        rng = self.rng
        quantity = str(line.quantity)
        if self.chance("sales_quantity_missing"):
            quantity = ""
        elif self.chance("sales_quantity_negative"):
            quantity = "-1"
        price = f"{line.price:.2f}"
        if self.chance("sales_price_missing"):
            price = ""
        elif self.chance("sales_price_dollar"):
            price = "$" + price
        store = self.messy_case(line.store, rng) if self.chance("sales_store_messy") else line.store
        line.row = [
            line.order_id, str(line.line_number), self.date_text(line.order_date), store, line.customer,
            line.sku, quantity, price, line.discount, line.payment,
        ]  # fmt: skip
        return line.row

    def with_duplicates(self, rows: list[list[str]]) -> list[list[str]]:
        copies = [list(r) for r in rows if self.chance("sales_exact_duplicate")]
        rows = rows + copies
        self.rng.shuffle(rows)
        return rows

    # sales --------------------------------------------------------------------------------------------------

    def history(self) -> list[Line]:
        """--sales-lines lines over three years (exact duplicates included), oldest order first."""
        days = (DAY0 - HISTORY_START).days + 1
        target = round(self.sales_lines / (1 + DQ_RATES["sales_exact_duplicate"]))
        customers = [c.customer_id for c in self.customers]
        lines: list[Line] = []
        while len(lines) < target:
            day = HISTORY_START + timedelta(days=self.rng.randrange(days))
            lines.extend(self.new_order_lines(day, self.stores, customers))
        lines = lines[:target]
        # order ids follow the order date, as a till would number them
        by_order: dict[str, list[Line]] = {}
        for line in lines:
            by_order.setdefault(line.order_id, []).append(line)
        orders = sorted(by_order.values(), key=lambda ls: (ls[0].order_date, ls[0].order_id))
        renumbered = []
        for number, order in enumerate(orders, start=1):
            for line in order:
                line.order_id = f"SO{number:08d}"
                renumbered.append(line)
        self.next_order = len(orders) + 1
        return renumbered

    def daily_sales(self) -> dict[date, list[Line]]:
        rng = self.rng
        result: dict[date, list[Line]] = {}
        customers = [c.customer_id for c in self.customers]
        for i, day in enumerate(DAILY):
            stores = self.stores + ([self.new_store] if day >= STORE_CHANGE_DAY else [])
            new_today = [c.customer_id for c in self.crm_new[day]]
            buyers = customers + new_today
            target = self.scaled(DAILY_SALES[i], 20)
            lines: list[Line] = []
            while len(lines) < target:
                late = self.chance("sales_late_order")
                order_day = day - timedelta(days=rng.randint(1, 5)) if late else day
                lines.extend(self.new_order_lines(order_day, stores, buyers))
            if day >= PRODUCT_CHANGE_DAY:  # the new list prices from the day they change
                for line in lines:
                    line.price = self.price_after_change.get(line.sku, line.price)
            # a customer the CRM sends tomorrow buys today (late-arriving customer): one order each
            orders = sorted({ln.order_id for ln in lines if ln.customer})
            for customer, order_id in zip(
                self.early_buyers.get(day, []), rng.sample(orders, len(orders)), strict=False
            ):
                for line in lines:
                    if line.order_id == order_id:
                        line.customer = customer
            result[day] = lines
            customers += new_today
        # unknown stores and products: placed on chosen lines, at least one of each (rare at small sizes)
        every = [ln for day in DAILY for ln in result[day]]
        n_store = self.count("sales_store_orphan", len(every), 1)
        n_sku = self.count("sales_product_orphan", len(every), 1)
        chosen = rng.sample(every, n_store + n_sku)
        for line in chosen[:n_store]:
            line.store = ORPHAN_STORE
        for line in chosen[n_store:]:
            line.sku = rng.choice(ORPHAN_SKUS)
        return result

    # products -----------------------------------------------------------------------------------------------

    def product_change(self) -> None:
        """29 Nov: three new products, list price changes, two category moves, two products deactivated."""
        rng = self.rng
        changed = rng.sample(self.products, self.scaled(14, 14))
        self.products_day2 = [replace(p) for p in self.products]
        by_sku = {p.sku: p for p in self.products_day2}
        prices, moves, off = changed[: len(changed) - 4], changed[-4:-2], changed[-2:]
        for p in prices:
            by_sku[p.sku].list_price = round(p.list_price * rng.choice([0.9, 1.05, 1.1]), 2)
        for p in moves:
            by_sku[p.sku].category = "BAK" if p.category != "BAK" else "SNK"
        for p in off:
            by_sku[p.sku].active = False
        start = 10001 + len(self.products)
        for i in range(self.scaled(3, 3)):
            code, _, _, items, (low, high) = rng.choice(CATEGORIES)
            price = round(rng.uniform(low, high), 2)
            self.products_day2.append(
                Product(
                    f"SKU-{start + i}",
                    f"{rng.choice(BRANDS)} {rng.choice(items)} {rng.choice(SIZES)}",
                    code,
                    round(price * 0.6, 2),
                    price,
                )  # fmt: skip
            )
        self.price_after_change = {p.sku: by_sku[p.sku].list_price for p in prices}

    def products_rows(self, products: list[Product], orphans: int) -> list[list[str]]:
        rng = self.rng
        rows = []
        for p in products:
            sku = self.messy_case(p.sku, rng) if self.chance("product_sku_messy") else p.sku
            price = f"{p.list_price:.2f}"
            if self.chance("product_price_dollar"):
                price = "$" + price
            active = rng.choice(IS_ACTIVE_YES if p.active else IS_ACTIVE_NO)
            rows.append([sku, p.name, p.category, f"{p.unit_cost:.2f}", price, active])
        for i in range(orphans):  # a product of an unknown category (rejected); it never sells
            rows.append([f"SKU-{77777 + i}", "Mystery Item Regular", "XXX", "1.00", "2.00", "Y"])
        for row in [list(r) for r in rows if self.chance("product_duplicate")] or [list(rows[0])]:
            rows.append(row)
        return rows

    # customers ----------------------------------------------------------------------------------------------

    def crm_plan(self) -> None:
        """Who each DELTA brings: new customers and changes; a few new ones buy the day before their delta."""
        rng = self.rng
        self.crm_new: dict[date, list[Customer]] = {}
        self.crm_changed: dict[date, list[Customer]] = {}
        self.early_buyers: dict[date, list[str]] = {}
        early_left = self.count("sales_customer_before_crm", self.sales_lines, 1)
        for i, day in enumerate(DAILY):
            total = self.scaled(DAILY_CRM[i], 10)
            new = round(total * CRM_NEW_SHARE)
            self.crm_new[day] = []
            for _ in range(new):
                self.crm_new[day].append(self.new_customer(self.next_customer, day))
                self.next_customer += 1
            changed = []
            for c in rng.sample(self.customers, total - new):
                c2 = replace(c, updated_at=self.new_customer(0, day).updated_at)
                what = rng.random()
                if what < 0.6 or what >= 0.99:
                    c2.tier = rng.choice([t for t, _ in TIERS if t != c.tier])
                if what >= 0.6:
                    c2.city, c2.state, _ = rng.choice([x for x in CITIES[:12] if x[0] != c.city])
                changed.append(c2)
            self.crm_changed[day] = changed
            if i >= 2 and early_left:  # from 29 Nov: sales the day before the customer's delta
                take = self.crm_new[day][:early_left]
                self.early_buyers[day - timedelta(days=1)] = [c.customer_id for c in take]
                early_left -= len(take)

    def customer_json(self, c: Customer) -> dict:
        rng = self.rng
        email = c.email.upper() if self.chance("customer_email_upper") else c.email
        state = self.messy_case(c.state, rng) if self.chance("customer_state_messy") else c.state
        tier = (
            rng.choice([c.tier.upper(), c.tier.lower(), f" {c.tier} "])
            if self.chance("customer_tier_messy")
            else c.tier
        )
        return {
            "customer_id": c.customer_id,
            "name": {"first": c.first, "last": c.last},
            "contact": {"email": email, "phone": c.phone},
            "address": {"city": None if self.chance("customer_city_null") else c.city, "state": state},
            "loyalty_tier": tier,
            "updated_at": f"{c.updated_at:%Y-%m-%dT%H:%M:%S}",
        }

    # returns ------------------------------------------------------------------------------------------------

    def return_quantity(self, sold: str, exceed: bool) -> int:
        if not sold.isdigit():  # the sale has no usable quantity: one unit
            return 1
        if exceed:
            return int(sold) + 1
        return min(int(sold), self.pick(RETURN_QUANTITIES))

    def reason(self) -> str | None:
        reason = self.rng.choice(REASONS)
        if self.chance("returns_reason_messy"):
            reason = self.rng.choice([reason.lower(), reason.upper(), reason.title(), f" {reason} "])
        return reason

    def return_record(self, rid: str, line: Line, day_limit: date, exceed: bool = False) -> dict:
        rng = self.rng
        returned_on = min(line.order_date + timedelta(days=rng.randint(0, 20)), day_limit)
        key = (line.order_id, line.line_number)
        sold = line.row[6]
        quantity = self.return_quantity(sold, exceed)
        self.returned[key] = self.returned.get(key, 0) + quantity
        return {
            "return_id": rid,
            "order_id": line.order_id,
            "line_number": line.line_number,
            "return_date": returned_on.isoformat(),
            "quantity": quantity,
            "reason": self.reason(),
        }

    def returns_history(self, history: list[Line]) -> list[dict]:
        rng = self.rng
        recent = [ln for ln in history if ln.order_date >= RETURNS_START]
        n = self.count("returns_history_per_line", self.sales_lines)
        records = []
        for i, line in enumerate(sorted(rng.sample(recent, n), key=lambda ln: (ln.order_id, ln.line_number))):
            exceed = self.chance("returns_history_exceeds")
            records.append(self.return_record(f"RTH{i + 1:05d}", line, DAY0, exceed))
        rng.shuffle(records)
        return records

    def returns_daily(self, history: list[Line], daily: dict[date, list[Line]]) -> dict[date, list[dict]]:
        rng = self.rng
        result = {}
        total = self.count("returns_daily_per_line", self.sales_lines, 7 * 10)
        late_left = self.count("returns_late_order", total, 1)
        recent = [ln for ln in history if ln.order_date >= DAY0 - timedelta(days=20)]
        returned_before = [ln for ln in history if (ln.order_id, ln.line_number) in self.returned]
        for i, day in enumerate(DAILY):
            n = total // 7 + (1 if i < total % 7 else 0)
            pool = recent + [ln for d in DAILY[:i] for ln in daily[d]]
            records = []
            short = self.count("returns_short_id", n, 1)
            for k in range(n):
                rid = f"RT{day:%Y%m%d}{k + 1:05d}" if k < n - short else f"RT{day:%Y%m%d}9{k + 1:03d}"
                if returned_before and self.chance("returns_daily_second_return"):
                    records.append(self.return_record(rid, rng.choice(returned_before), day, exceed=True))
                else:
                    records.append(self.return_record(rid, rng.choice(pool), day))
            # the provided data's specials, at least one of each per day
            specials = [r for r in records if r["reason"] is not None]
            rng.shuffle(specials)
            for rec in specials[: self.count("returns_yesterday", n, 1)]:
                rec["return_date"], rec["reason"] = "yesterday", None
            orphans = self.count("returns_orphan", n, 1)
            for rec in specials[len(specials) // 2 : len(specials) // 2 + orphans]:
                rec["order_id"], rec["line_number"] = ORPHAN_ORDER, 1
            if late_left and i < len(DAILY) - 1:  # its sale arrives in tomorrow's file
                tomorrow = [ln for ln in daily[DAILY[i + 1]] if ln.order_date <= day and ln.row[6].isdigit()]
                for ln, rec in zip(tomorrow[:late_left], records[:late_left], strict=False):
                    rec["order_id"], rec["line_number"] = ln.order_id, ln.line_number
                    rec["return_date"] = day.isoformat()
                    rec["quantity"] = 1
                    late_left -= 1
            returned_before += [ln for ln in pool if (ln.order_id, ln.line_number) in self.returned]
            result[day] = records
        return result

    # writing ------------------------------------------------------------------------------------------------

    def run(self, out: Path) -> list[Path]:
        self.build()
        self.crm_plan()
        self.product_change()
        written: list[Path] = []
        landing = out / "Landing"

        def path(source: str, day: date, name: str) -> Path:
            p = landing / source / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            written.append(p)
            return p

        # stores: Day 0, then day 3 with the new store and the rename
        write_csv(path("store_master", DAY0, f"stores_{DAY0:%Y%m%d}.csv"),
                  ["store_code", "store_name", "city", "state", "region", "open_date"],
                  [self.store_row(s) for s in self.stores])  # fmt: skip
        day3 = [replace(s, name=s.name + " Midtown") if s.code == self.renamed else s for s in self.stores]
        write_csv(path("store_master", STORE_CHANGE_DAY, f"stores_{STORE_CHANGE_DAY:%Y%m%d}.csv"),
                  ["store_code", "store_name", "city", "state", "region", "open_date"],
                  [self.store_row(s) for s in day3 + [self.new_store]])  # fmt: skip

        # products: Day 0 (with the unknown-category product), then day 2
        categories = [[code, name, dept] for code, name, dept, _, _ in CATEGORIES]
        orphans = self.count("product_category_orphan", len(self.products), 1)
        write_xlsx(path("erp_products", DAY0, f"products_{DAY0:%Y%m%d}.xlsx"),
                   self.products_rows(self.products, orphans), categories)  # fmt: skip
        write_xlsx(path("erp_products", PRODUCT_CHANGE_DAY, f"products_{PRODUCT_CHANGE_DAY:%Y%m%d}.xlsx"),
                   self.products_rows(self.products_day2, 0), categories)  # fmt: skip

        # customers: FULL (one customer listed twice), then a DELTA a day
        full = [self.customer_json(c) for c in self.customers]
        full += [dict(full[i]) for i in self.rng.sample(range(len(full)), self.count("customer_duplicate",
                 len(full), 1))]  # fmt: skip
        write_json(path("crm_customers", DAY0, f"customers_{DAY0:%Y%m%d}.json"),
                   {"extract_type": "FULL", "extract_date": DAY0.isoformat(), "record_count": len(full),
                    "customers": full})  # fmt: skip
        for day in DAILY:
            delta = [self.customer_json(c) for c in self.crm_new[day] + self.crm_changed[day]]
            self.rng.shuffle(delta)
            write_json(path("crm_customers", day, f"customers_{day:%Y%m%d}.json"),
                       {"extract_type": "DELTA", "extract_date": day.isoformat(), "record_count": len(delta),
                        "customers": delta})  # fmt: skip

        # sales: the history, then the daily files (with the corrections on 1 Dec)
        history = self.history()
        rows = self.with_duplicates([self.write_line(ln) for ln in history])
        write_csv(path("pos_sales", DAY0, f"sales_history_{HISTORY_START:%Y%m%d}_{DAY0:%Y%m%d}.csv"),
                  SALES_COLUMNS, rows)  # fmt: skip
        daily = self.daily_sales()
        corrections_day = DAILY[3]  # 1 Dec
        for day in DAILY:
            rows = [self.write_line(ln) for ln in daily[day]]
            if day == corrections_day:
                earlier = [ln for d in DAILY[:3] for ln in daily[d] if ln.row[6].isdigit()]
                for ln in self.rng.sample(earlier, self.count("sales_corrections", self.sales_lines, 1)):
                    fixed = list(ln.row)
                    fixed[6] = str(int(fixed[6]) + 1)  # a corrected quantity, the same key
                    rows.append(fixed)
            write_csv(path("pos_sales", day, f"sales_{day:%Y%m%d}.csv"), SALES_COLUMNS,
                      self.with_duplicates(rows))  # fmt: skip

        # returns: one year of history, then the daily files
        write_json(
            path("returns", DAY0, f"returns_history_{DAY0:%Y%m%d}.json"), self.returns_history(history)
        )
        for day, records in self.returns_daily(history, daily).items():
            write_json(path("returns", day, f"returns_{day:%Y%m%d}.json"), records)
        return written

    def store_row(self, s: Store) -> list[str]:
        rng = self.rng
        state = self.messy_case(s.state, rng) if self.chance("store_state_messy") else s.state
        region = f" {s.region} " if self.chance("store_region_spaces") else s.region
        opened = f"{s.open_date:%d/%m/%Y}" if self.chance("store_date_dmy") else s.open_date.isoformat()
        return [s.code, s.name, s.city, state, region, opened]


# --- files: byte for byte the same every time ---------------------------------------------------------------


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8", newline="\n")


def write_xlsx(path: Path, products: list[list[str]], categories: list[list[str]]) -> None:
    """Two sheets, every cell text (as delivered); the zip is rewritten with a fixed date on every entry."""
    from openpyxl import Workbook

    wb = Workbook()
    sheet = wb.active
    sheet.title = "Products"
    sheet.append(["SKU", "Product Name", "Category Code", "Unit Cost", "List Price", "Is Active"])
    for row in products:
        sheet.append(row)
    cats = wb.create_sheet("Categories")
    cats.append(["Category Code", "Category Name", "Department"])
    for row in categories:
        cats.append(row)
    fixed = datetime(*XLSX_DATE)
    wb.properties.created = wb.properties.modified = fixed
    buffer = io.BytesIO()
    wb.save(buffer)
    with zipfile.ZipFile(buffer) as src, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "docProps/core.xml":  # openpyxl stamps "modified" with the clock on save
                data = _fixed_core(data)
            dst.writestr(zipfile.ZipInfo(item.filename, date_time=XLSX_DATE), data, zipfile.ZIP_DEFLATED)


def _fixed_core(xml: bytes) -> bytes:
    import re

    stamp = b"1980-01-01T00:00:00Z"
    return re.sub(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(<)", rb"\g<1>" + stamp + rb"\g<2>", xml)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--out", type=Path, required=True, help="Output data root (gets a Landing folder)")
    p.add_argument("--sales-lines", type=int, default=500_000, help="Lines in the sales history file")
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args(argv)
    if args.sales_lines < 10_000:
        p.error("--sales-lines must be at least 10,000 (the problems need room at their real rates)")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    landing = args.out / "Landing"
    if landing.exists() and any(landing.rglob("*")):
        print(f"{landing} is not empty: choose a new --out (files are never overwritten)", file=sys.stderr)
        return 2
    files = Generator(args.sales_lines, args.seed).run(args.out)
    for p in files:
        print(f"{p.relative_to(args.out)}  {p.stat().st_size:,} bytes")
    print(f"{len(files)} files under {landing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
