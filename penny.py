import requests
import sqlite3
import json
import re
import hashlib

from datetime import date, timedelta
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, parse_qs


BASE_URL = "https://www.penny.ro"
DATABASE = "penny_products.db"
PAGE_SIZE = 50

today = date.today()
offer_date = today - timedelta(days=7) if today.weekday() < 2 else today
week = offer_date.isocalendar().week

CATEGORY_URL = (
    f"{BASE_URL}/categorie/"
    f"oferte-site-kw{week}-oferte-penny-card"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Referer": CATEGORY_URL
}


# HTTP session
session = requests.Session()
session.headers.update(HEADERS)


def get_page(page_number):
    response = session.get(
        CATEGORY_URL,
        params={"page": page_number},
        timeout=30
    )
    response.raise_for_status()
    return response.text


def extract_nuxt_data(html):
    soup = BeautifulSoup(html, "html.parser")

    print("\n========== PENNY RESPONSE DEBUG ==========")
    print("HTML length:", len(html))
    print("Page title:", soup.title.get_text(strip=True) if soup.title else None)

    scripts = soup.find_all("script")
    print("\nScript count:", len(scripts))

    for i, script in enumerate(scripts):
        script_id = script.get("id")
        script_type = script.get("type")
        content = script.string or script.get_text()

        print(
            f"Script {i}:",
            "id =", script_id,
            "| type =", script_type,
            "| length =", len(content)
        )

        if "product-group" in content:
            print("  >>> CONTAINS product-group")

        if "__NUXT_DATA__" in content:
            print("  >>> CONTAINS __NUXT_DATA__")

    script = soup.find("script", id="__NUXT_DATA__")

    if not script:
        print("\nNo __NUXT_DATA__ script found.")
        print("HTML preview:")
        print(html[:3000])
        raise RuntimeError("Nuxt data script missing.")

    raw = script.string or script.get_text()

    print("\nNuxt payload length:", len(raw))
    print("Contains product-group:", "product-group" in raw)
    print("Contains products:", "products" in raw)
    print("Contains LAMÂI:", "LAMÂI" in raw)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = json.loads(raw.replace("\n", ""))

    print("\nParsed payload type:", type(data).__name__)

    if isinstance(data, list):
        print("Payload elements:", len(data))
        print("First 10 elements:")
        for i, value in enumerate(data[:10]):
            print(i, repr(value)[:500])

    elif isinstance(data, dict):
        print("Top-level keys:", list(data.keys())[:50])

    print("\nFirst occurrence of product-group:")
    position = raw.find("product-group")

    if position >= 0:
        print(raw[max(0, position - 300):position + 1000])
    else:
        print("NOT FOUND")

    print("========== END DEBUG ==========\n")
    return data


def resolve(data, value):
    if type(value) is int and 0 <= value < len(data):
        return data[value]
    return value


def get_field(data, obj, field):
    obj = resolve(data, obj)
    if not isinstance(obj, dict):
        return None
    return resolve(data, obj.get(field))


def walk_nuxt_objects(data):
    stack = [data]
    visited = set()

    while stack:
        obj = resolve(data, stack.pop())

        if not isinstance(obj, (dict, list)):
            continue

        object_id = id(obj)
        if object_id in visited:
            continue

        visited.add(object_id)
        yield obj

        if isinstance(obj, dict):
            stack.extend(obj.values())
        else:
            stack.extend(obj)


def find_product_groups(data):
    groups = {}

    for obj in walk_nuxt_objects(data):
        if not isinstance(obj, dict):
            continue

        for key, reference in obj.items():
            if not isinstance(key, str) or not key.startswith("product-group-"):
                continue

            match = re.search(r'"page"\s*:\s*(\d+)', key)
            if not match:
                continue

            page_index = int(match.group(1))
            group = resolve(data, reference)

            if isinstance(group, dict):
                groups[(page_index, key)] = group

    return groups


def find_product_group(data, requested_page):
    root = resolve(data, data[1].get("data"))
    root = resolve(data, root[1])

    if not isinstance(root, dict):
        raise RuntimeError("Could not find Nuxt root object.")

    target_page = str(requested_page)

    for key, reference in root.items():
        if not key.startswith("page-with-products-"):
            continue

        match = re.search(r'"page"\s*:\s*"(\d+)"', key)

        if not match or match.group(1) != target_page:
            continue

        page_data = resolve(data, reference)

        print("FOUND PAGE KEY:", key)
        print("PAGE DATA TYPE:", type(page_data).__name__)

        if not isinstance(page_data, dict):
            raise RuntimeError("Page data is not a dictionary.")

        return page_data, key

    available = [
        key for key in root
        if isinstance(key, str) and key.startswith("page-with-products-")
    ]

    raise RuntimeError(
        f"Could not find page {requested_page}. Available entries: {available}"
    )


def get_total_pages(html):
    soup = BeautifulSoup(html, "html.parser")
    page_numbers = []

    for link in soup.find_all("a", href=True):
        params = parse_qs(urlparse(link["href"]).query)

        if "page" not in params:
            continue

        try:
            page_numbers.append(int(params["page"][0]))
        except (ValueError, IndexError):
            pass

    if page_numbers:
        return max(page_numbers)

    data = extract_nuxt_data(html)
    groups = find_product_groups(data)

    if groups:
        first_group = next(iter(groups.values()))
        pages = resolve(data, first_group.get("pages"))

        if pages:
            return int(pages)

    raise RuntimeError("Could not determine Penny's total page count.")


def format_price(value):
    if value is None:
        return None

    try:
        return f"{float(value) / 100:.2f}"
    except (ValueError, TypeError):
        return None


def stable_database_id(product_key):
    digest = hashlib.sha256(str(product_key).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big") & 0x7FFFFFFFFFFFFFFF


def extract_products(data, requested_page):
    group, group_key = find_product_group(data, requested_page)
    print("GROUP:", group_key)

    product_references = resolve(data, group.get("products"))

    if not isinstance(product_references, list):
        raise RuntimeError("Invalid products list in Nuxt data.")

    print("BATCH PRODUCTS:", len(product_references))

    total = resolve(data, group.get("total"))
    pages = resolve(data, group.get("pages"))
    products = []

    for product_reference in product_references:
        item = resolve(data, product_reference)

        if not isinstance(item, dict):
            continue

        name = get_field(data, item, "name")
        slug = get_field(data, item, "slug")
        sku = get_field(data, item, "sku")
        penny_id = get_field(data, item, "productId")

        price = get_field(data, item, "price")
        regular = get_field(data, price, "regular")
        loyalty = get_field(data, price, "loyalty")

        regular_price = get_field(data, regular, "value")
        card_price = get_field(data, loyalty, "value")
        regular_unit_price = get_field(data, regular, "perStandardizedQuantity")
        card_unit_price = get_field(data, loyalty, "perStandardizedQuantity")

        images = get_field(data, item, "images")
        image = resolve(data, images[0]) if isinstance(images, list) and images else None

        product_key = penny_id or sku or slug

        if not product_key:
            print("Skipping product without identifier:", name)
            continue

        product = {
            "id": stable_database_id(product_key),
            "penny_product_id": str(penny_id) if penny_id else None,
            "sku": sku,
            "name": name,
            "url": urljoin(BASE_URL, "/products/" + (slug or "")),
            "image": image,
            "regular_price": format_price(regular_price),
            "card_price": format_price(card_price),
            "regular_unit_price": format_price(regular_unit_price),
            "card_unit_price": format_price(card_unit_price)
        }

        products.append(product)

    return products, total, pages


# SQLite setup
conn = sqlite3.connect(DATABASE)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    name TEXT,
    url TEXT,
    image TEXT,
    regular_price TEXT,
    card_price TEXT,
    regular_unit_price TEXT,
    card_unit_price TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
""")

cursor.execute("PRAGMA table_info(products)")
existing_columns = {column[1] for column in cursor.fetchall()}

new_columns = {
    "sku": "TEXT",
    "penny_product_id": "TEXT"
}

for column_name, column_type in new_columns.items():
    if column_name not in existing_columns:
        cursor.execute(f"ALTER TABLE products ADD COLUMN {column_name} {column_type}")

conn.commit()


def save_products(products):
    for product in products:
        cursor.execute("""
            INSERT INTO products (
                id, name, url, image, regular_price, card_price,
                regular_unit_price, card_unit_price, sku,
                penny_product_id, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(id)
            DO UPDATE SET
                name = excluded.name,
                url = excluded.url,
                image = excluded.image,
                regular_price = excluded.regular_price,
                card_price = excluded.card_price,
                regular_unit_price = excluded.regular_unit_price,
                card_unit_price = excluded.card_unit_price,
                sku = excluded.sku,
                penny_product_id = excluded.penny_product_id,
                updated_at = CURRENT_TIMESTAMP
        """, (
            product["id"],
            product["name"],
            product["url"],
            product["image"],
            product["regular_price"],
            product["card_price"],
            product["regular_unit_price"],
            product["card_unit_price"],
            product["sku"],
            product["penny_product_id"]
        ))

    conn.commit()


# Main scraper
try:
    print("=" * 55)
    print(f"PENNY OFFERS - KW{week}")
    print("Category:", CATEGORY_URL)
    print("=" * 55)

    all_products = {}

    print("\nDownloading page 1...")
    first_html = get_page(1)
    total_pages = get_total_pages(first_html)

    print("Pages found:", total_pages)

    expected_total = None

    for page_number in range(1, total_pages + 1):
        print(f"\nDownloading page {page_number} of {total_pages}...")

        html = first_html if page_number == 1 else get_page(page_number)
        nuxt_data = extract_nuxt_data(html)

        batch, page_total, page_count = extract_products(nuxt_data, page_number)

        if not batch:
            raise RuntimeError(f"Page {page_number} returned no products.")

        if page_total is not None:
            if expected_total is None:
                expected_total = int(page_total)
            elif int(page_total) != expected_total:
                raise RuntimeError("Penny's reported product total changed between pages.")

        new_count = 0

        for product in batch:
            key = product["penny_product_id"] or product["sku"] or product["id"]

            if key not in all_products:
                new_count += 1

            all_products[key] = product

        print("New unique products:", new_count)
        print("Running total:", len(all_products))

    print("\n" + "=" * 55)
    print("SCRAPING COMPLETE")
    print("Unique products:", len(all_products))
    print("Expected products:", expected_total)
    print("=" * 55)

    if not all_products:
        raise RuntimeError("No products were extracted.")

    if expected_total is not None and len(all_products) != expected_total:
        raise RuntimeError(
            f"Incomplete scrape: collected {len(all_products)} products, "
            f"but Penny reports {expected_total}. Database was not modified."
        )

    products_to_save = list(all_products.values())
    save_products(products_to_save)

    if expected_total is not None:
        current_ids = [product["id"] for product in products_to_save]
        placeholders = ",".join("?" for _ in current_ids)

        cursor.execute(
            f"DELETE FROM products WHERE id NOT IN ({placeholders})",
            current_ids
        )
        conn.commit()

        print("\nOld products removed after successful verification.")

    else:
        print("\nPenny's total was unavailable. Existing database records were preserved.")

    print("\nDatabase updated successfully.")
    print("File:", DATABASE)
    print("Products saved:", len(products_to_save))

finally:
    conn.close()
    session.close()
