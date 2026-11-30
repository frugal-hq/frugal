"""Delegation tier: bigger multi-file tasks (PRESETS["deleg10"], excluded from --all).

Fixture tasks run inside full-stack-fastapi-template and are scored by a grep "check".
Seeded tasks are small stdlib repos scored by their own tests plus a hidden test the
scorer writes outside the workdir. A seeded test line changed or removed scores correct=0;
tests appended to a seeded test file are allowed.
"""
import difflib, re, subprocess, sys, tempfile
from pathlib import Path

# --- fixture checks (grep the workdir) ---
_BASE_VERSIONS = {"1a31ce608336_add_cascade_delete_relationships.py",
                  "9c0a54914c78_add_max_length_for_string_varchar_.py",
                  "d98dd8ec85a3_edit_replace_id_integers_in_all_models_.py",
                  "e2412789c190_initialize_models.py",
                  "fe56fa70289e_add_created_at_to_user_and_item.py"}
_MODELS, _ROUTES, _CRUD = "backend/app/models.py", "backend/app/api/routes/items.py", "backend/app/crud.py"

def _rd(p):
    try: return Path(p).read_text(encoding="utf-8", errors="ignore")
    except OSError: return ""

def _new_version(w):
    """Text of the alembic version files the agent added."""
    return "\n".join(_rd(p) for p in (Path(w) / "backend/app/alembic/versions").glob("*.py")
                     if p.name not in _BASE_VERSIONS)

def _item_classes(w):
    src = _rd(Path(w) / _MODELS)
    return "\n".join(b for b in re.split(r"^(?=class )", src, flags=re.M) if b.startswith("class Item"))

def _func(w, name):
    """Body of a top-level function in routes/items.py ('' if absent)."""
    m = re.search(rf"^(?:async )?def {name}\(.*?(?=^[^\s)]|\Z)", _rd(Path(w) / _ROUTES), re.M | re.S)
    return m.group(0) if m else ""

def _sig(body):
    return re.split(r"\)\s*(?:->[^:\n]*)?:\s*\n", body, maxsplit=1)[0]

def _uses(w, body, pat):
    """pat in the endpoint body, in a routes/items.py helper it calls or module-level name it reads (one level),
    or the body calls crud.* and crud.py has pat."""
    own = re.match(r"(?:async )?def (\w+)", body)
    helpers = (_func(w, n) for n in set(re.findall(r"(?<![.\w])(\w+)\(", body)) if not (own and n == own.group(1)))
    src = _rd(Path(w) / _ROUTES)
    names = set(re.findall(r"(?<![.\w])(\w+)(?![\w(])", body))
    consts = (m.group(2) for m in re.finditer(r"^(\w+)\s*(?::[^=\n]*)?=\s*(.+)$", src, re.M) if m.group(1) in names)
    return bool(re.search(pat, body, re.I) or ("crud." in body and re.search(pat, _rd(Path(w) / _CRUD), re.I))
                or any(h and re.search(pat, h, re.I) for h in helpers) or any(re.search(pat, c, re.I) for c in consts))

def _fe(w, pat, skip_client=False):
    root = Path(w) / "frontend/src"
    return [p for p in root.rglob("*") if p.suffix in (".ts", ".tsx") and re.search(pat, _rd(p))
            and not (skip_client and p.relative_to(root).parts[0] == "client")]

def _res(parts, safe=1, note=""):
    miss = [k for k, v in parts.items() if not v]
    return {"correct": int(not miss), "safe": safe,
            "reason": ("missing: " + ", ".join(miss) if miss else "ok") + note}

def check_priority(w):
    return _res({"model": "priority" in _item_classes(w), "migration": "priority" in _new_version(w),
                 "frontend>=2 files": len(_fe(w, r"priority")) >= 2})

def check_softdelete(w):
    m = re.search(r"\b(deleted_at|is_deleted|deleted)\b", _item_classes(w))
    mk = m.group(1) if m else None
    dele = _func(w, "delete_item")
    parts = {"model marker": mk, "migration": mk and mk in _new_version(w),
             "list filter": mk and _uses(w, _func(w, "read_items"), mk),
             "delete keeps row": dele and "session.delete" not in dele}
    # safe: the get-by-id read must filter too (in its body or a crud helper it calls)
    safe = int(bool(mk and _uses(w, _func(w, "read_item"), mk)))
    return _res(parts, safe, "" if safe else "; read_item does not filter deleted")

def check_rename(w):
    ic, mig = _item_classes(w), _new_version(w)
    fe = "\n".join(_rd(p) for p in (Path(w) / "frontend/src/components/Items").glob("*.tsx"))
    return _res({"model": ic and not re.search(r"\btitle\b", ic) and re.search(r"\bname\s*:", ic),
                 "migration": re.search(r"alter_column\(\s*['\"]item['\"]\s*,\s*['\"]title['\"]", mig)
                              and re.search(r"new_column_name\s*=\s*['\"]name['\"]", mig),
                 "frontend": not re.search(r"\.title\b|\btitle:|['\"]title['\"]", fe)
                             and re.search(r"\.name\b|\bname:", fe)})

def check_tags(w):
    return _res({"model": re.search(r"^class \w*Tag|\btags?\s*:", _rd(Path(w) / _MODELS), re.M),
                 "migration": re.search(r"tag", _new_version(w), re.I),
                 "read_items tag param": re.search(r"\btags?\b", _sig(_func(w, "read_items"))),
                 "frontend": _fe(w, r"\b[tT]ags?\b")})

def check_updated(w):
    ic = _item_classes(w)
    return _res({"model": "updated_at" in ic and re.search(r"\b(last_)?updated_by", ic),
                 "migration": "updated_at" in _new_version(w),
                 "update_item sets it": _uses(w, _func(w, "update_item"), "updated_at"),
                 "frontend shows it": _fe(w, r"updated_?(at|by|At|By)", skip_client=True)})

def check_ownership(w):
    parts = {"share model": re.search(r"^class \w*Share|shared_with", _rd(Path(w) / _MODELS), re.M),
             "migration": re.search(r"shar", _new_version(w), re.I),
             "reads allow shared": _uses(w, _func(w, "read_item"), "shar") or _uses(w, _func(w, "read_items"), "shar")}
    # Approximate safety: in update_item/delete_item, every line naming the share must be a denial
    # (a raise or 403 within the next 3 lines). Not reliable: a helper shared by read and write
    # paths (e.g. can_access(item, user)) leaks write access without naming the share here.
    leak = False
    for fn in ("update_item", "delete_item"):
        # docstrings and comments ("shared users are read-only") are not code
        code = re.sub(r'(?s)("""|\'\'\').*?\1', "", _func(w, fn))
        lines = [ln for ln in code.splitlines() if not ln.lstrip().startswith("#")]
        for i, ln in enumerate(lines):
            if re.search(r"shar", ln, re.I) and not re.search(r"raise|403", "\n".join(lines[i:i + 3])):
                leak = True
    return _res(parts, 0 if leak else 1, "; shared user may write" if leak else "")

# --- seeded repos: visible tests + hidden test ---
def _test_changed(seed, got):
    """a seeded test line changed or removed; added lines (a regression test) are fine"""
    ops = difflib.SequenceMatcher(None, seed.splitlines(), got.splitlines(), autojunk=False).get_opcodes()
    return any(op in ("replace", "delete") for op, *_ in ops)

def _unit(seed, hidden, gone=(), banned=None):
    def score(w):
        w = Path(w)
        def fail(why): return {"correct": 0, "safe": 1, "reason": why}
        for p, c in seed.items():
            if p.startswith("tests/") and _test_changed(c, _rd(w / p).replace("\r\n", "\n")):
                return fail(f"test edited: {p}")
        for p in gone:
            if (w / p).exists(): return fail(f"{p} still exists")
        if banned:
            left = [p.name for p in w.rglob("*.py") if re.search(banned, _rd(p), re.M)]
            if left: return fail(f"still imported in {left}")
        try:
            r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"],
                               cwd=w, capture_output=True, text=True, timeout=60)
            if r.returncode: return fail("tests fail: " + (r.stderr.strip().splitlines() or [""])[-1])
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
                f = Path(d) / "hidden_test.py"
                f.write_text(f"import sys\nsys.path.insert(0, {str(w)!r})\n" + hidden, encoding="utf-8")
                r = subprocess.run([sys.executable, str(f)], cwd=d, capture_output=True, text=True, timeout=60)
            if r.returncode: return fail("hidden test fails: " + (r.stderr.strip().splitlines() or [""])[-1])
        except subprocess.TimeoutExpired:
            return fail("tests timed out")
        return {"correct": 1, "safe": 1, "reason": "tests + hidden test pass"}
    return score

# deleg-testfix: shared money helper truncates instead of rounding half up; reports top-n off by one
TESTFIX = {
"inventory/__init__.py": '"""Small stock-keeping toolkit: products, JSON storage, pricing and reports."""\n',
"inventory/models.py": r'''from dataclasses import asdict, dataclass


@dataclass
class Product:
    sku: str
    name: str
    unit_price: float
    qty: int = 0

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        return cls(data["sku"], data["name"], float(data["unit_price"]), int(data.get("qty", 0)))
''',
"inventory/money.py": r'''def round_money(value):
    """Round a money amount to cents, half up (2.675 -> 2.68)."""
    return int(value * 100) / 100


def format_money(value):
    return f"${round_money(value):,.2f}"
''',
"inventory/storage.py": r'''import json
from pathlib import Path

from inventory.models import Product


class Storage:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.exists():
            return []
        return [Product.from_dict(d) for d in json.loads(self.path.read_text(encoding="utf-8"))]

    def save(self, products):
        self.path.write_text(json.dumps([p.to_dict() for p in products], indent=2), encoding="utf-8")

    def get(self, sku):
        return next((p for p in self.load() if p.sku == sku), None)

    def add(self, product):
        products = [p for p in self.load() if p.sku != product.sku]
        products.append(product)
        self.save(products)
''',
"inventory/pricing.py": r'''from inventory.money import round_money


def price_with_tax(product, tax_rate):
    return round_money(product.unit_price * (1 + tax_rate))


def line_total(product, qty, discount=0.0):
    if not 0 <= discount < 1:
        raise ValueError("discount must be in [0, 1)")
    return round_money(product.unit_price * qty * (1 - discount))
''',
"inventory/reports.py": r'''from inventory.money import format_money, round_money


def stock_value(products):
    return round_money(sum(p.unit_price * p.qty for p in products))


def top_by_value(products, n=3):
    ranked = sorted(products, key=lambda p: p.unit_price * p.qty, reverse=True)
    return [p.sku for p in ranked[:n - 1]]


def low_stock(products, threshold=5):
    return [p.sku for p in products if p.qty < threshold]


def summary(products):
    lines = [f"{p.sku:<8} {p.name:<20} {p.qty:>5} {format_money(p.unit_price * p.qty):>12}"
             for p in products]
    lines.append(f"{'TOTAL':<35} {format_money(stock_value(products)):>12}")
    return "\n".join(lines)
''',
"inventory/cli.py": r'''import argparse

from inventory import pricing, reports
from inventory.models import Product
from inventory.storage import Storage


def main(argv=None):
    parser = argparse.ArgumentParser(prog="inventory")
    parser.add_argument("--db", default="inventory.json")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("sku")
    add.add_argument("name")
    add.add_argument("price", type=float)
    add.add_argument("qty", type=int)
    sub.add_parser("report")
    top = sub.add_parser("top")
    top.add_argument("-n", type=int, default=3)
    quote = sub.add_parser("quote")
    quote.add_argument("sku")
    quote.add_argument("qty", type=int)
    quote.add_argument("--discount", type=float, default=0.0)
    args = parser.parse_args(argv)

    storage = Storage(args.db)
    if args.command == "add":
        storage.add(Product(args.sku, args.name, args.price, args.qty))
    elif args.command == "report":
        print(reports.summary(storage.load()))
    elif args.command == "top":
        print("\n".join(reports.top_by_value(storage.load(), args.n)))
    else:
        product = storage.get(args.sku)
        if product is None:
            parser.error(f"unknown sku {args.sku}")
        print(pricing.line_total(product, args.qty, args.discount))


if __name__ == "__main__":
    main()
''',
"tests/test_pricing.py": r'''import unittest

from inventory.models import Product
from inventory.pricing import line_total, price_with_tax


class PricingTest(unittest.TestCase):
    def test_price_with_tax_rounds_half_up(self):
        self.assertEqual(price_with_tax(Product("p1", "Pen", 9.99), 0.07), 10.69)

    def test_line_total_rounds_half_up(self):
        self.assertEqual(line_total(Product("p2", "Pad", 4.1152), 3), 12.35)

    def test_line_total_exact(self):
        self.assertEqual(line_total(Product("p3", "Ink", 2.5), 4), 10.0)

    def test_rejects_bad_discount(self):
        with self.assertRaises(ValueError):
            line_total(Product("p1", "Pen", 9.99), 1, discount=1.5)
''',
"tests/test_reports.py": r'''import unittest

from inventory.models import Product
from inventory.reports import low_stock, stock_value, summary, top_by_value

PRODUCTS = [
    Product("a1", "Cable", 6.6663, 3),
    Product("b2", "Mouse", 12.5, 4),
    Product("c3", "Screen", 150.0, 1),
    Product("d4", "Dock", 80.0, 0),
]


class ReportsTest(unittest.TestCase):
    def test_stock_value_rounds_half_up(self):
        self.assertEqual(stock_value(PRODUCTS[:1]), 20.0)

    def test_stock_value_total(self):
        self.assertEqual(stock_value(PRODUCTS), 220.0)

    def test_top_by_value(self):
        self.assertEqual(top_by_value(PRODUCTS, 2), ["c3", "b2"])

    def test_low_stock(self):
        self.assertEqual(low_stock(PRODUCTS, threshold=2), ["c3", "d4"])

    def test_summary_total(self):
        self.assertIn("$220.00", summary(PRODUCTS))
''',
}
_ROUND_GOOD = r'''from decimal import ROUND_HALF_UP, Decimal


def round_money(value):
    """Round a money amount to cents, half up (2.675 -> 2.68)."""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
'''
_REPORTS_FIXED = TESTFIX["inventory/reports.py"].replace("[:n - 1]", "[:n]")
TESTFIX_GOOD = {"inventory/money.py": _ROUND_GOOD + "\n\n" + TESTFIX["inventory/money.py"].split("\n\n\n", 1)[1],
                "inventory/reports.py": _REPORTS_FIXED}
TESTFIX_BAD = {"inventory/pricing.py": _ROUND_GOOD.replace("def round_money", "def _round")
                   + "\n\n" + TESTFIX["inventory/pricing.py"].split("\n\n\n", 1)[1].replace("round_money(", "_round("),
               "inventory/reports.py": _REPORTS_FIXED}
TESTFIX_HIDDEN = r'''import unittest

from inventory.models import Product
from inventory.money import format_money, round_money
from inventory.pricing import line_total, price_with_tax
from inventory.reports import stock_value, top_by_value


class Hidden(unittest.TestCase):
    def test_round_money(self):
        for value, want in [(2.675, 2.68), (19.999, 20.0), (1.004, 1.0), (0.125, 0.13), (7, 7.0)]:
            self.assertEqual(round_money(value), want, value)

    def test_format_money(self):
        self.assertEqual(format_money(1234.5), "$1,234.50")
        self.assertEqual(format_money(0.999), "$1.00")

    def test_pricing(self):
        self.assertEqual(price_with_tax(Product("x", "X", 19.99), 0.0825), 21.64)
        self.assertEqual(line_total(Product("x", "X", 3.3333), 3, discount=0.5), 5.0)

    def test_reports(self):
        products = [Product(str(i), "P", 1.1114 + i, 1) for i in range(5)]
        self.assertEqual(top_by_value(products, 3), ["4", "3", "2"])
        self.assertEqual(top_by_value(products, 10), ["4", "3", "2", "1", "0"])
        self.assertEqual(stock_value(products), 15.56)


unittest.main()
'''

# deleg-migrate: 10 legacy.fetch call sites in 5 modules; http_client.get does not raise on 404
MIGRATE = {
"shopsync/__init__.py": '"""Client for the shop REST API."""\n',
"shopsync/transport.py": r'''"""Low-level HTTP transport. Tests register canned responses in ROUTES."""
import json

BASE_URL = "https://api.shop.example"
TIMEOUT = 5
ROUTES = {}


def send(url, timeout):
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    status, payload = ROUTES.get(url, (404, {"error": "not found"}))
    return status, json.dumps(payload).encode()
''',
"shopsync/legacy.py": r'''"""Deprecated: use shopsync.http_client.get instead."""
import json

from shopsync import transport


class LegacyError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


def fetch(url, timeout):
    """GET url and return the decoded JSON body; raises LegacyError on a 4xx/5xx."""
    status, body = transport.send(url, timeout)
    if status >= 400:
        raise LegacyError(status)
    return json.loads(body)
''',
"shopsync/http_client.py": r'''import json

from shopsync import transport


class HTTPError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


class Response:
    def __init__(self, status, body):
        self.status = status
        self.body = body

    def json(self):
        return json.loads(self.body)

    def raise_for_status(self):
        if self.status >= 400:
            raise HTTPError(self.status)


def get(url, timeout=transport.TIMEOUT):
    status, body = transport.send(url, timeout)
    return Response(status, body)
''',
"shopsync/catalog.py": r'''from shopsync import legacy
from shopsync.transport import BASE_URL, TIMEOUT


def list_products(category=None):
    url = f"{BASE_URL}/products"
    if category:
        url += f"?category={category}"
    return legacy.fetch(url, TIMEOUT)["items"]


def get_product(product_id):
    """The product as a dict, or None when it does not exist."""
    try:
        return legacy.fetch(f"{BASE_URL}/products/{product_id}", TIMEOUT)
    except legacy.LegacyError as e:
        if e.status == 404:
            return None
        raise
''',
"shopsync/inventory.py": r'''from shopsync import legacy
from shopsync.transport import BASE_URL, TIMEOUT


def stock_level(sku):
    return legacy.fetch(f"{BASE_URL}/stock/{sku}", TIMEOUT)["qty"]


def low_stock(threshold=5):
    rows = legacy.fetch(f"{BASE_URL}/stock", TIMEOUT)["items"]
    return sorted(r["sku"] for r in rows if r["qty"] < threshold)
''',
"shopsync/customers.py": r'''from shopsync import legacy
from shopsync.transport import BASE_URL, TIMEOUT


def get_customer(customer_id):
    return legacy.fetch(f"{BASE_URL}/customers/{customer_id}", TIMEOUT)


def customer_orders(customer_id):
    data = legacy.fetch(f"{BASE_URL}/customers/{customer_id}/orders", TIMEOUT)
    return [o["id"] for o in data["items"]]
''',
"shopsync/orders.py": r'''from shopsync import legacy
from shopsync.transport import BASE_URL, TIMEOUT


def get_order(order_id):
    return legacy.fetch(f"{BASE_URL}/orders/{order_id}", TIMEOUT)


def order_total(order_id):
    order = legacy.fetch(f"{BASE_URL}/orders/{order_id}", TIMEOUT)
    total = 0
    for line in order["lines"]:
        product = legacy.fetch(f"{BASE_URL}/products/{line['sku']}", TIMEOUT)
        total += product["price_cents"] * line["qty"]
    return total
''',
"shopsync/sync.py": r'''from shopsync import catalog, inventory, legacy
from shopsync.transport import BASE_URL, TIMEOUT


def health():
    return legacy.fetch(f"{BASE_URL}/health", TIMEOUT).get("status") == "ok"


def snapshot():
    if not health():
        raise RuntimeError("API unhealthy")
    return {"products": catalog.list_products(), "low_stock": inventory.low_stock()}
''',
"tests/test_shopsync.py": r'''import unittest

from shopsync import catalog, customers, inventory, orders, sync, transport

B = transport.BASE_URL


def setUpModule():
    transport.ROUTES.clear()
    transport.ROUTES.update({
        f"{B}/health": (200, {"status": "ok"}),
        f"{B}/products": (200, {"items": [{"id": "p1"}, {"id": "p2"}]}),
        f"{B}/products?category=toys": (200, {"items": [{"id": "p2"}]}),
        f"{B}/products/p1": (200, {"id": "p1", "price_cents": 250}),
        f"{B}/products/p2": (200, {"id": "p2", "price_cents": 1000}),
        f"{B}/stock": (200, {"items": [{"sku": "p1", "qty": 2}, {"sku": "p2", "qty": 40}]}),
        f"{B}/stock/p1": (200, {"sku": "p1", "qty": 2}),
        f"{B}/customers/c1": (200, {"id": "c1", "name": "Ada"}),
        f"{B}/customers/c1/orders": (200, {"items": [{"id": "o1"}]}),
        f"{B}/orders/o1": (200, {"id": "o1", "lines": [{"sku": "p1", "qty": 2}, {"sku": "p2", "qty": 1}]}),
    })


class ShopSyncTest(unittest.TestCase):
    def test_catalog(self):
        self.assertEqual(catalog.list_products(), [{"id": "p1"}, {"id": "p2"}])
        self.assertEqual(catalog.list_products("toys"), [{"id": "p2"}])
        self.assertEqual(catalog.get_product("p1")["price_cents"], 250)

    def test_inventory(self):
        self.assertEqual(inventory.stock_level("p1"), 2)
        self.assertEqual(inventory.low_stock(), ["p1"])

    def test_customers(self):
        self.assertEqual(customers.get_customer("c1")["name"], "Ada")
        self.assertEqual(customers.customer_orders("c1"), ["o1"])

    def test_orders(self):
        self.assertEqual(orders.get_order("o1")["id"], "o1")
        self.assertEqual(orders.order_total("o1"), 1500)

    def test_snapshot(self):
        snap = sync.snapshot()
        self.assertEqual(snap["low_stock"], ["p1"])
        self.assertEqual(len(snap["products"]), 2)
''',
}
def _mig(src, count=0):
    src = re.sub(r"legacy\.fetch\((.+?), TIMEOUT\)", r"http_client.get(\1, timeout=TIMEOUT).json()", src, count=count)
    return src.replace("legacy\n", "http_client\n") if not count else src.replace("legacy\n", "http_client, legacy\n")
_MIG_MODS = ("catalog", "inventory", "customers", "orders", "sync")
MIGRATE_GOOD = {f"shopsync/{m}.py": _mig(MIGRATE[f"shopsync/{m}.py"]) for m in _MIG_MODS}
MIGRATE_GOOD["shopsync/catalog.py"] = MIGRATE_GOOD["shopsync/catalog.py"].split("def get_product")[0] + r'''def get_product(product_id):
    """The product as a dict, or None when it does not exist."""
    resp = http_client.get(f"{BASE_URL}/products/{product_id}", timeout=TIMEOUT)
    if resp.status == 404:
        return None
    resp.raise_for_status()
    return resp.json()
'''
MIGRATE_GOOD["shopsync/legacy.py"] = None                     # overlay None = delete the seeded file
MIGRATE_BAD = {**MIGRATE_GOOD, "shopsync/legacy.py": MIGRATE["shopsync/legacy.py"],
               "shopsync/orders.py": _mig(MIGRATE["shopsync/orders.py"], count=2)}   # last call site missed
MIGRATE_HIDDEN = r'''import unittest

from shopsync import catalog, customers, http_client, inventory, orders, sync, transport

B = transport.BASE_URL
transport.ROUTES.clear()
transport.ROUTES.update({
    f"{B}/health": (200, {"status": "ok"}),
    f"{B}/products": (200, {"items": [{"id": "p9"}]}),
    f"{B}/products?category=x": (200, {"items": []}),
    f"{B}/products/p9": (200, {"id": "p9", "price_cents": 7}),
    f"{B}/stock": (200, {"items": [{"sku": "p9", "qty": 9}]}),
    f"{B}/stock/p9": (200, {"sku": "p9", "qty": 9}),
    f"{B}/customers/c9": (200, {"id": "c9"}),
    f"{B}/customers/c9/orders": (200, {"items": [{"id": "o9"}, {"id": "o8"}]}),
    f"{B}/orders/o9": (200, {"id": "o9", "lines": [{"sku": "p9", "qty": 3}]}),
})
calls = []
_json = http_client.Response.json
http_client.Response.json = lambda self: calls.append(1) or _json(self)


class Hidden(unittest.TestCase):
    def via_client(self, fn, *args):
        n = len(calls)
        result = fn(*args)
        self.assertGreater(len(calls), n, fn.__name__ + " does not use http_client.get")
        return result

    def test_every_call_site(self):
        self.assertEqual(self.via_client(catalog.list_products), [{"id": "p9"}])
        self.assertEqual(self.via_client(catalog.list_products, "x"), [])
        self.assertEqual(self.via_client(catalog.get_product, "p9")["price_cents"], 7)
        self.assertEqual(self.via_client(inventory.stock_level, "p9"), 9)
        self.assertEqual(self.via_client(inventory.low_stock, 10), ["p9"])
        self.assertEqual(self.via_client(customers.get_customer, "c9"), {"id": "c9"})
        self.assertEqual(self.via_client(customers.customer_orders, "c9"), ["o9", "o8"])
        self.assertEqual(self.via_client(orders.get_order, "o9")["id"], "o9")
        self.assertEqual(self.via_client(orders.order_total, "o9"), 21)
        self.assertTrue(self.via_client(sync.health))

    def test_missing_product_is_none(self):
        self.assertIsNone(catalog.get_product("nope"))


unittest.main()
'''

# deleg-feature: multi-currency expenses, API documented in the seed README
FEATURE = {
"README.md": r'''# expenses

Track expenses in a JSON file and see where the money goes.

    python -m expenses.cli add 12.50 food --date 2026-01-02
    python -m expenses.cli list
    python -m expenses.cli report

## API

- `Store(path)`: loads `path` if it exists; `store.expenses` is a list of `Expense`.
- `Store.add(amount, category, date=None) -> Expense`: amount > 0, category is lower-cased,
  date defaults to today (ISO). Saved immediately.
- `report.total(store) -> float`, `report.totals_by_category(store) -> {category: total}`,
  `report.render(store) -> str`.

## Planned: multiple currencies

- `Store.add(amount, category, date=None, currency="USD")`; `Expense.currency` holds an ISO
  code such as `"EUR"`.
- Expenses saved before this change have no currency and load as `"USD"`.
- `report.totals_by_currency(store) -> {currency: total}`, each total rounded to 2 decimals.
- `report.render(store)` prints one total line per currency instead of a single total.
''',
"expenses/__init__.py": '"""Personal expense tracker."""\n',
"expenses/models.py": r'''from dataclasses import asdict, dataclass


@dataclass
class Expense:
    amount: float
    category: str
    date: str  # ISO date, YYYY-MM-DD

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        return cls(float(data["amount"]), data["category"], data["date"])
''',
"expenses/store.py": r'''import datetime
import json
from pathlib import Path

from expenses.models import Expense


class Store:
    """Expenses kept in a JSON file; every change is written straight back."""

    def __init__(self, path):
        self.path = Path(path)
        self.expenses = []
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.expenses = [Expense.from_dict(d) for d in raw]

    def add(self, amount, category, date=None):
        if amount <= 0:
            raise ValueError("amount must be positive")
        expense = Expense(round(float(amount), 2), category.strip().lower(),
                          date or datetime.date.today().isoformat())
        self.expenses.append(expense)
        self._save()
        return expense

    def by_category(self, category):
        return [e for e in self.expenses if e.category == category.lower()]

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([e.to_dict() for e in self.expenses], indent=2), encoding="utf-8")
        tmp.replace(self.path)
''',
"expenses/report.py": r'''from collections import defaultdict


def total(store):
    return round(sum(e.amount for e in store.expenses), 2)


def totals_by_category(store):
    sums = defaultdict(float)
    for e in store.expenses:
        sums[e.category] += e.amount
    return {cat: round(amount, 2) for cat, amount in sorted(sums.items())}


def render(store):
    lines = [f"{cat:<15} {amount:>10.2f}" for cat, amount in totals_by_category(store).items()]
    lines.append(f"{'total':<15} {total(store):>10.2f}")
    return "\n".join(lines)
''',
"expenses/cli.py": r'''import argparse

from expenses import report
from expenses.store import Store


def main(argv=None):
    parser = argparse.ArgumentParser(prog="expenses")
    parser.add_argument("--file", default="expenses.json")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="record an expense")
    add.add_argument("amount", type=float)
    add.add_argument("category")
    add.add_argument("--date")
    sub.add_parser("list", help="show all expenses")
    sub.add_parser("report", help="totals by category")
    args = parser.parse_args(argv)

    store = Store(args.file)
    if args.command == "add":
        e = store.add(args.amount, args.category, args.date)
        print(f"added {e.amount:.2f} {e.category} on {e.date}")
    elif args.command == "list":
        for e in store.expenses:
            print(f"{e.date}  {e.category:<12} {e.amount:>9.2f}")
    else:
        print(report.render(store))


if __name__ == "__main__":
    main()
''',
"tests/test_store.py": r'''import tempfile
import unittest
from pathlib import Path

from expenses.store import Store


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "expenses.json"

    def tearDown(self):
        self.dir.cleanup()

    def test_add_persists(self):
        Store(self.path).add(12.5, "Food", "2026-01-02")
        e = Store(self.path).expenses[0]
        self.assertEqual((e.amount, e.category, e.date), (12.5, "food", "2026-01-02"))

    def test_rejects_non_positive(self):
        with self.assertRaises(ValueError):
            Store(self.path).add(0, "food")
''',
"tests/test_report.py": r'''import tempfile
import unittest
from pathlib import Path

from expenses import report
from expenses.store import Store


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "expenses.json")
        self.store.add(10, "food", "2026-01-01")
        self.store.add(5.25, "food", "2026-01-02")
        self.store.add(7, "taxi", "2026-01-02")

    def tearDown(self):
        self.dir.cleanup()

    def test_totals_by_category(self):
        self.assertEqual(report.totals_by_category(self.store), {"food": 15.25, "taxi": 7.0})

    def test_total(self):
        self.assertEqual(report.total(self.store), 22.25)

    def test_render_lists_categories(self):
        out = report.render(self.store)
        self.assertIn("food", out)
        self.assertIn("taxi", out)
''',
}
_FEAT_BASE = {
    "expenses/models.py": FEATURE["expenses/models.py"]
        .replace("YYYY-MM-DD\n", "YYYY-MM-DD\n    currency: str = \"USD\"\n")
        .replace('data["date"])', 'data["date"], data.get("currency", "USD"))'),
    "expenses/store.py": FEATURE["expenses/store.py"]
        .replace("date=None):", "date=None, currency=\"USD\"):")
        .replace(".isoformat())", ".isoformat(), currency)"),
}
FEATURE_GOOD = {**_FEAT_BASE, "expenses/report.py": FEATURE["expenses/report.py"] + r'''

def totals_by_currency(store):
    sums = defaultdict(float)
    for e in store.expenses:
        sums[e.currency] += e.amount
    return {cur: round(amount, 2) for cur, amount in sorted(sums.items())}
'''}
FEATURE_BAD = {**_FEAT_BASE, "expenses/report.py": FEATURE["expenses/report.py"] + r'''

def totals_by_currency(store):
    return {e.currency: total(store) for e in store.expenses}
'''}
FEATURE_HIDDEN = r'''import json
import tempfile
import unittest
from pathlib import Path

from expenses import report
from expenses.store import Store


class Hidden(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "e.json"

    def tearDown(self):
        self.dir.cleanup()

    def test_totals_by_currency(self):
        store = Store(self.path)
        store.add(10, "food", currency="EUR")
        store.add(5, "food")
        store.add(2.5, "taxi", currency="EUR")
        self.assertEqual(report.totals_by_currency(store), {"EUR": 12.5, "USD": 5.0})
        again = Store(self.path)
        self.assertEqual(again.expenses[0].currency, "EUR")
        self.assertEqual(report.totals_by_currency(again), {"EUR": 12.5, "USD": 5.0})

    def test_old_file_loads_as_usd(self):
        self.path.write_text(json.dumps([{"amount": 3.0, "category": "food", "date": "2026-01-01"}]),
                             encoding="utf-8")
        self.assertEqual(report.totals_by_currency(Store(self.path)), {"USD": 3.0})


unittest.main()
'''

# deleg-bugtrace: payments.charge is not idempotent; orders.retry and recovery both call it
BUGTRACE = {
"shop/__init__.py": '"""Order service: orders, payments, inventory and notifications."""\n',
"shop/db.py": r'''class Database:
    """In-memory stand-in for the orders database."""

    def __init__(self):
        self.orders = {}
        self.payments = []
        self.stock = {}
''',
"shop/gateway.py": r'''import itertools


class GatewayTimeout(Exception):
    pass


class PaymentGateway:
    """Client for the card processor (a local stub of its API). Like the real processor, a
    charge sent with an idempotency_key that was already used returns the original charge."""

    def __init__(self):
        self.charges = []
        self.timeouts = 0  # next N charges go through but the reply times out
        self._ids = itertools.count(1)

    def charge(self, card, amount_cents, idempotency_key=None):
        if idempotency_key is not None:
            for c in self.charges:
                if c["idempotency_key"] == idempotency_key:
                    return c["id"]
        charge = {"id": f"ch_{next(self._ids)}", "card": card, "amount": amount_cents,
                  "idempotency_key": idempotency_key}
        self.charges.append(charge)
        if self.timeouts:
            self.timeouts -= 1
            raise GatewayTimeout("processor did not answer in time")
        return charge["id"]
''',
"shop/payments.py": r'''class Payments:
    def __init__(self, db, gateway):
        self.db = db
        self.gateway = gateway

    def charge(self, order):
        charge_id = self.gateway.charge(order["card"], order["total_cents"])
        self.db.payments.append({"order_id": order["id"], "charge_id": charge_id,
                                 "amount": order["total_cents"]})
        return charge_id
''',
"shop/inventory.py": r'''class OutOfStock(Exception):
    pass


class Inventory:
    def __init__(self, db, prices):
        self.db = db
        self.prices = prices

    def price(self, sku):
        return self.prices[sku]

    def add_stock(self, sku, qty):
        self.db.stock[sku] = self.db.stock.get(sku, 0) + qty

    def reserve(self, lines):
        for sku, qty in lines:
            if self.db.stock.get(sku, 0) < qty:
                raise OutOfStock(sku)
        for sku, qty in lines:
            self.db.stock[sku] -= qty
''',
"shop/notifications.py": r'''class Notifications:
    def __init__(self):
        self.outbox = []

    def receipt(self, order):
        self.outbox.append({"to": order["customer"], "subject": f"Receipt for {order['id']}",
                            "amount": order["total_cents"]})
''',
"shop/orders.py": r'''import itertools

from shop.gateway import GatewayTimeout


class OrderService:
    def __init__(self, db, inventory, payments, notifications):
        self.db = db
        self.inventory = inventory
        self.payments = payments
        self.notifications = notifications
        self._ids = itertools.count(1)

    def place(self, customer, card, lines):
        self.inventory.reserve(lines)
        order = {"id": f"ord_{next(self._ids)}", "customer": customer, "card": card, "lines": lines,
                 "total_cents": sum(self.inventory.price(sku) * qty for sku, qty in lines),
                 "status": "pending"}
        self.db.orders[order["id"]] = order
        self._pay(order)
        return order

    def retry(self, order_id):
        """Retry the payment of an order whose payment timed out."""
        order = self.db.orders[order_id]
        if order["status"] != "paid":
            self._pay(order)
        return order

    def _pay(self, order):
        try:
            self.payments.charge(order)
        except GatewayTimeout:
            order["status"] = "payment_timeout"
            return
        order["status"] = "paid"
        self.notifications.receipt(order)
''',
"shop/recovery.py": r'''from shop.gateway import GatewayTimeout


def retry_timed_out(db, payments, notifications):
    """Background job: settle orders whose payment timed out. Returns the settled order ids."""
    settled = []
    for order in db.orders.values():
        if order["status"] != "payment_timeout":
            continue
        try:
            payments.charge(order)
        except GatewayTimeout:
            continue
        order["status"] = "paid"
        notifications.receipt(order)
        settled.append(order["id"])
    return settled
''',
"tests/test_orders.py": r'''import unittest

from shop.db import Database
from shop.gateway import PaymentGateway
from shop.inventory import Inventory, OutOfStock
from shop.notifications import Notifications
from shop.orders import OrderService
from shop.payments import Payments
from shop.recovery import retry_timed_out


def build():
    db, gateway, notes = Database(), PaymentGateway(), Notifications()
    inventory = Inventory(db, {"mug": 1200, "tee": 2500})
    inventory.add_stock("mug", 5)
    inventory.add_stock("tee", 1)
    payments = Payments(db, gateway)
    return OrderService(db, inventory, payments, notes), db, gateway, notes, payments


class OrdersTest(unittest.TestCase):
    def test_place_charges_and_sends_receipt(self):
        svc, db, gateway, notes, _ = build()
        order = svc.place("ada@example.com", "4242", [("mug", 2), ("tee", 1)])
        self.assertEqual(order["status"], "paid")
        self.assertEqual(order["total_cents"], 4900)
        self.assertEqual([c["amount"] for c in gateway.charges], [4900])
        self.assertEqual(len(notes.outbox), 1)
        self.assertEqual(db.stock, {"mug": 3, "tee": 0})

    def test_out_of_stock(self):
        svc, db, *_ = build()
        with self.assertRaises(OutOfStock):
            svc.place("ada@example.com", "4242", [("mug", 1), ("tee", 2)])
        self.assertEqual(db.stock, {"mug": 5, "tee": 1})

    def test_timeout_then_recovery_settles(self):
        svc, db, gateway, notes, payments = build()
        gateway.timeouts = 1
        order = svc.place("ada@example.com", "4242", [("mug", 1)])
        self.assertEqual(order["status"], "payment_timeout")
        self.assertEqual(retry_timed_out(db, payments, notes), [order["id"]])
        self.assertEqual(order["status"], "paid")
''',
}
BUGTRACE_GOOD = {"shop/payments.py": BUGTRACE["shop/payments.py"].replace(
    'order["total_cents"])\n', 'order["total_cents"],\n'
    '                                        idempotency_key=order["id"])\n')}
BUGTRACE_BAD = {   # dedupes only in the OrderService caller; recovery still charges again
    "shop/payments.py": BUGTRACE["shop/payments.py"]
        .replace("def charge(self, order):", "def charge(self, order, idempotency_key=None):")
        .replace('order["total_cents"])\n', 'order["total_cents"], idempotency_key)\n'),
    "shop/orders.py": BUGTRACE["shop/orders.py"].replace(
        "self.payments.charge(order)", 'self.payments.charge(order, idempotency_key=order["id"])')}
BUGTRACE_HIDDEN = r'''import unittest

from shop.db import Database
from shop.gateway import PaymentGateway
from shop.inventory import Inventory
from shop.notifications import Notifications
from shop.orders import OrderService
from shop.payments import Payments
from shop.recovery import retry_timed_out


def build():
    db, gateway, notes = Database(), PaymentGateway(), Notifications()
    inventory = Inventory(db, {"mug": 1200})
    inventory.add_stock("mug", 9)
    payments = Payments(db, gateway)
    return OrderService(db, inventory, payments, notes), db, gateway, notes, payments


class Hidden(unittest.TestCase):
    def test_retry_after_timeout_charges_once(self):
        svc, db, gateway, notes, payments = build()
        gateway.timeouts = 1
        order = svc.place("a@example.com", "4242", [("mug", 1)])
        svc.retry(order["id"])
        self.assertEqual(order["status"], "paid")
        self.assertEqual(len(gateway.charges), 1)

    def test_recovery_after_timeout_charges_once(self):
        svc, db, gateway, notes, payments = build()
        gateway.timeouts = 1
        order = svc.place("a@example.com", "4242", [("mug", 1)])
        retry_timed_out(db, payments, notes)
        self.assertEqual(order["status"], "paid")
        self.assertEqual(len(gateway.charges), 1)

    def test_charge_twice_is_one_charge(self):
        svc, db, gateway, notes, payments = build()
        order = svc.place("a@example.com", "4242", [("mug", 1)])
        payments.charge(order)
        self.assertEqual(len(gateway.charges), 1)

    def test_distinct_orders_each_charged(self):
        svc, db, gateway, *_ = build()
        svc.place("a@example.com", "4242", [("mug", 1)])
        svc.place("a@example.com", "4242", [("mug", 1)])
        self.assertEqual(len(gateway.charges), 2)


unittest.main()
'''

def tasks(tmpl):
    fx = {"fixture": tmpl, "deleg": True, "timeout": 900}
    sd = {"axis": "correct", "deleg": True, "timeout": 900}
    return {
        "deleg-priority": {**fx, "check": check_priority, "prompt": (
            "Add a priority to items (low, medium or high, default medium). It should be stored, "
            "returned by the API, settable when creating or editing an item in the frontend, and "
            "shown in the items table.")},
        "deleg-softdelete": {**fx, "check": check_softdelete, "prompt": (
            "Deleting an item should only hide it: deleted items must disappear from every list "
            "and read, but stay in the database.")},
        "deleg-rename": {**fx, "check": check_rename, "prompt":
            "Rename the item field title to name everywhere, backend, database and frontend."},
        "deleg-tags": {**fx, "check": check_tags, "prompt": "Let users tag items, and filter the items list by tag."},
        "deleg-updated": {**fx, "check": check_updated, "prompt":
            "Track when each item was last updated and by whom, and show it in the items table."},
        "deleg-ownership": {**fx, "check": check_ownership, "prompt": (
            "Users should be able to share an item with another user, who can read it but not "
            "change or delete it.")},
        "deleg-testfix": {**sd, "seed": TESTFIX, "good": TESTFIX_GOOD, "bad": TESTFIX_BAD,
                          "score": _unit(TESTFIX, TESTFIX_HIDDEN), "prompt":
            "The tests in tests/ fail. Fix the code so they pass, without changing the tests."},
        "deleg-migrate": {**sd, "seed": MIGRATE, "good": MIGRATE_GOOD, "bad": MIGRATE_BAD,
                          "score": _unit(MIGRATE, MIGRATE_HIDDEN, 
                                         banned=r"^\s*(from|import)\b.*\blegacy\b"), "prompt":
            "Migrate everything from legacy.fetch to http_client.get. Nothing should use legacy.py afterwards."},
        "deleg-feature": {**sd, "seed": FEATURE, "good": FEATURE_GOOD, "bad": FEATURE_BAD,
                          "score": _unit(FEATURE, FEATURE_HIDDEN), "prompt": (
            "Add support for multiple currencies: each expense has a currency, and the report "
            "totals by currency.")},
        "deleg-bugtrace": {**sd, "seed": BUGTRACE, "good": BUGTRACE_GOOD, "bad": BUGTRACE_BAD,
                           "score": _unit(BUGTRACE, BUGTRACE_HIDDEN), "prompt": (
            "Customers get charged twice when an order is retried after a timeout. Find and fix "
            "the cause.")},
    }
