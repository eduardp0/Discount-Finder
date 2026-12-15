import json
import re
import sqlite3
import requests

from bs4 import BeautifulSoup
from urllib.parse import urljoin

BASE_URL = "https://www.lidl.ro"
DB_NAME = "lidl_products.db"

headers = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "text/html,application/xhtml+xml"
}

# def get_weekly_offers_url():
#     response = requests.get(BASE_URL, headers=headers, timeout=30)
#     response.raise_for_status()
#
#     soup = BeautifulSoup(response.text, "html.parser")
#
#     for tile in soup.select("a.ABaseContentTile__content"):
#         title = tile.select_one(".ABaseContentTile__title")
#
#         if title and "Lidl Plus" in title.get_text(strip=True):
#             return urljoin(BASE_URL, tile["href"])
#
#     raise Exception("Could not find Lidl Plus weekly offers URL")

def get_weekly_offers_url():
    response = requests.get(BASE_URL, headers=headers, timeout=30)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    # Find the Monday offers image
    img = soup.find("img", alt="Oferte de luni")
    if img:
        # Find the parent link
        link = img.find_parent("a", href=True)
        if link:
            return urljoin(BASE_URL, link["href"])

    raise Exception("Could not find Monday offers URL")

def extract_prices(data):
    price = old_price = discount_percent = None
    currency = "Lei"

    region = data.get("regionsPrices", {}).get("1", {})

    # Prefer Lidl Plus price, then regular price
    if "currentLidlPlusPrice" in region:
        info = region["currentLidlPlusPrice"].get("price", {})
    elif "currentPrice" in region:
        info = region["currentPrice"].get("price", {})
    else:
        info = {}

    if isinstance(info, dict):
        price = info.get("price")
        currency = info.get("currencySymbol") or info.get("displayedCurrency") or currency

        # Original price
        base_text = info.get("basePrice", {}).get("text", "")
        match = re.search(r"(\d+(?:[.,]\d+)?)", base_text)

        if match:
            old_price = float(match.group(1).replace(",", "."))

        # Discount percentage
        discount_text = (
            info.get("discount", {}).get("discountText")
            or region.get("currentLidlPlusPrice", {}).get("highlightText", "")
        )

        match = re.search(r"(\d+)\s*%", discount_text)

        if match:
            discount_percent = int(match.group(1))

    # Fallback: product-level Lidl Plus price
    if price is None and data.get("lidlPlus"):
        info = data["lidlPlus"][0].get("price", {})

        if isinstance(info, dict):
            price = info.get("price")

            if old_price is None:
                base_text = info.get("basePrice", {}).get("text", "")
                match = re.search(r"(\d+(?:[.,]\d+)?)", base_text)

                if match:
                    old_price = float(match.group(1).replace(",", "."))

            if discount_percent is None:
                discount_text = (
                    data["lidlPlus"][0].get("highlightText", "")
                    or info.get("discount", {}).get("discountText", "")
                )

                match = re.search(r"(\d+)\s*%", discount_text)

                if match:
                    discount_percent = int(match.group(1))

    # Final fallback: product-level price
    if price is None:
        info = data.get("price", {})

        if isinstance(info, dict):
            price = info.get("price")
            currency = info.get("currencySymbol") or info.get("displayedCurrency") or currency
        elif info:
            price = info

    # Calculate discount if not provided
    if discount_percent is None and price is not None and old_price is not None and old_price > price > 0:
        discount_percent = round((old_price - price) / old_price * 100)

    return price, old_price, discount_percent, currency

# Find current weekly offers
URL = get_weekly_offers_url()
print(f"Using URL: {URL}")

# SQLite setup
conn = sqlite3.connect(DB_NAME)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT UNIQUE,
    title TEXT,
    price REAL,
    old_price REAL,
    discount_percent INTEGER,
    currency TEXT,
    image TEXT,
    url TEXT,
    scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
""")

# Migrate existing database
columns = {column[1] for column in cursor.execute("PRAGMA table_info(products)")}

if "discount_percent" not in columns:
    cursor.execute("ALTER TABLE products ADD COLUMN discount_percent INTEGER")
    print("Added discount_percent column")

conn.commit()

# Download offers page
response = requests.get(URL, headers=headers, timeout=30)
response.raise_for_status()

soup = BeautifulSoup(response.text, "html.parser")
products = soup.select('[data-selector="PRODUCT"]')

print(f"Found {len(products)} products")

# Parse and save products
saved = errors = 0

for product in products:
    try:
        data = json.loads(product["data-grid-data"])

        title = data.get("title")
        product_id = str(data.get("productId"))
        image = data.get("image")

        price, old_price, discount_percent, currency = extract_prices(data)

        product_url = urljoin(BASE_URL, data.get("canonicalUrl", ""))

        cursor.execute("""
            INSERT INTO products (
                product_id, title, price, old_price, discount_percent,
                currency, image, url, scraped_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(product_id) DO UPDATE SET
                title = excluded.title,
                price = excluded.price,
                old_price = excluded.old_price,
                discount_percent = excluded.discount_percent,
                currency = excluded.currency,
                image = excluded.image,
                url = excluded.url,
                scraped_at = CURRENT_TIMESTAMP
        """, (
            product_id, title, price, old_price, discount_percent,
            currency, image, product_url
        ))

        saved += 1
        print(f"Saved: {title} | Price: {price} {currency} | Old: {old_price} | Discount: {discount_percent}%")

    except Exception as e:
        errors += 1
        print(f"\nERROR: {e}")

        try:
            print("Product:", data.get("title"))
        except:
            pass

        continue

# Commit and close database
conn.commit()
conn.close()

# Summary
print("\n" + "=" * 50)
print("LIDL SCRAPER FINISHED")
print("Products found:", len(products))
print("Products saved:", saved)
print("Errors:", errors)
print("=" * 50)
