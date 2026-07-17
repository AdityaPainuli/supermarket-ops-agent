"""Seed catalogue: ~30 realistic kirana SKUs with HSN codes and GST slabs.

Slabs follow the assignment's convention: loose/unbranded staples and fresh
produce 0%, packaged staples 5%, dairy fats and namkeen 12%, FMCG
(detergent, soap, chocolate, personal care) 18%. Prices are rupees here and
converted to paise on insert. A few SKUs are deliberately seeded near their
reorder level (Maggi, Surf Excel) so low-stock and oversell demos work out
of the box.
"""

import sqlite3

from .gst import to_paise

# (name, brand, variant, unit, is_loose, hsn, gst_rate, cost ₹, sell ₹, qty, reorder)
SEED_PRODUCTS = [
    # -- 0%: loose staples & fresh produce -------------------------------
    ("Loose Atta (Chakki)",        None,          None,    "kg",     1, "1101", 0,  "32",  "38",  80, 20),
    ("Loose Rice (Sona Masoori)",  None,          None,    "kg",     1, "1006", 0,  "48",  "58", 100, 25),
    ("Loose Toor Dal",             None,          None,    "kg",     1, "0713", 0, "110", "135",  40, 10),
    ("Loose Chana Dal",            None,          None,    "kg",     1, "0713", 0,  "75",  "90",  30, 10),
    ("Loose Moong Dal",            None,          None,    "kg",     1, "0713", 0,  "95", "115",  25,  8),
    ("Loose Besan",                None,          None,    "kg",     1, "1106", 0,  "70",  "85",  20,  5),
    ("Onion",                      None,          None,    "kg",     1, "0703", 0,  "22",  "30",  50, 15),
    ("Potato",                     None,          None,    "kg",     1, "0701", 0,  "18",  "25",  60, 15),
    ("Tomato",                     None,          None,    "kg",     1, "0702", 0,  "25",  "35",  30, 10),
    ("Salt",                       "Tata",        "1kg",   "packet", 0, "2501", 0,  "24",  "28",  50, 12),
    ("Bread",                      "Britannia",   "400g",  "packet", 0, "1905", 0,  "27",  "32",  12,  6),
    ("Eggs",                       None,          None,    "dozen",  0, "0407", 0,  "72",  "84",  15,  6),
    # -- 5%: packaged staples --------------------------------------------
    ("Loose Sugar",                None,          None,    "kg",     1, "1701", 5,  "38",  "44",  70, 20),
    ("Atta",                       "Aashirvaad",  "5kg",   "packet", 0, "1101", 5, "245", "270",  30,  8),
    ("Basmati Rice",               "India Gate",  "1kg",   "packet", 0, "1006", 5, "125", "148",  20,  6),
    ("Sunflower Oil",              "Fortune",     "1L",    "packet", 0, "1512", 5, "128", "145",  35, 10),
    ("Coconut Oil",                "Parachute",   "200ml", "packet", 0, "1513", 5,  "72",  "85",  18,  6),
    ("Taaza Milk (UHT)",           "Amul",        "1L",    "packet", 0, "0401", 5,  "68",  "74",  24, 12),
    ("Curd",                       "Mother Dairy","400g",  "packet", 0, "0403", 5,  "32",  "38",  15,  8),
    ("Red Label Tea",              "Brooke Bond", "250g",  "packet", 0, "0902", 5, "128", "145",  22,  6),
    ("Agarbatti",                  "Mangaldeep",  "90 sticks", "packet", 0, "3307", 5, "42", "55", 25, 8),
    # -- 12%: dairy fats, namkeen, instant food ---------------------------
    ("Butter",                     "Amul",        "100g",  "packet", 0, "0405", 12, "52",  "62",  20,  8),
    ("Ghee",                       "Amul",        "500ml", "packet", 0, "0405", 12, "285", "325", 12,  4),
    ("Maggi Noodles",              "Nestlé",      "70g",   "packet", 0, "1902", 12, "12",  "14",   6, 24),
    ("Aloo Bhujia",                "Haldiram",    "200g",  "packet", 0, "2106", 12, "45",  "55",  18,  6),
    ("Masala Munch",               "Kurkure",     "90g",   "packet", 0, "2106", 12, "16",  "20",  30, 10),
    # -- 18%: FMCG --------------------------------------------------------
    ("Parle-G Gold Biscuits",      "Parle",       "100g",  "packet", 0, "1905", 18, "8",   "10",  60, 20),
    ("Good Day Biscuits",          "Britannia",   "200g",  "packet", 0, "1905", 18, "38",  "45",  25,  8),
    ("Easy Wash Detergent",        "Surf Excel",  "500g",  "packet", 0, "3402", 18, "58",  "68",   4,  6),
    ("Dishwash Bar",               "Vim",         "200g",  "piece",  0, "3402", 18, "10",  "12",  40, 12),
    ("Soap",                       "Lifebuoy",    "100g",  "piece",  0, "3401", 18, "28",  "34",  36, 12),
    ("Shampoo",                    "Clinic Plus", "340ml", "packet", 0, "3305", 18, "155", "182", 10,  4),
    ("MaxFresh Toothpaste",        "Colgate",     "150g",  "packet", 0, "3306", 18, "88",  "104", 15,  6),
    ("Dairy Milk Chocolate",       "Cadbury",     "52g",   "packet", 0, "1806", 18, "38",  "45",  28, 10),
]


def seed_if_empty(conn: sqlite3.Connection) -> int:
    """Insert the catalogue if products is empty. Returns rows inserted."""
    (count,) = conn.execute("SELECT COUNT(*) FROM products").fetchone()
    if count:
        return 0
    conn.executemany(
        """INSERT INTO products
           (name, brand, variant, unit, is_loose, hsn, gst_rate,
            cost_price, sell_price, qty, reorder_level)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (name, brand, variant, unit, is_loose, hsn, gst_rate,
             to_paise(cost), to_paise(sell), qty, reorder)
            for (name, brand, variant, unit, is_loose, hsn, gst_rate,
                 cost, sell, qty, reorder) in SEED_PRODUCTS
        ],
    )
    return len(SEED_PRODUCTS)
