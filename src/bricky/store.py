import csv
import gzip
import re
import sqlite3
from collections import Counter
from pathlib import Path

from bricky.matching import SetCheck, check_set

SCHEMA = """
CREATE TABLE IF NOT EXISTS colors (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, rgb TEXT, is_trans INTEGER);
CREATE TABLE IF NOT EXISTS part_categories (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS parts (
    part_num TEXT PRIMARY KEY, name TEXT NOT NULL,
    part_cat_id INTEGER REFERENCES part_categories(id), part_material TEXT,
    popularity INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS themes (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, parent_id INTEGER,
    root_id INTEGER NOT NULL, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sets (
    set_num TEXT PRIMARY KEY, name TEXT NOT NULL, year INTEGER,
    theme_id INTEGER, num_parts INTEGER, img_url TEXT);
CREATE TABLE IF NOT EXISTS part_images (
    part_num TEXT NOT NULL, color_id INTEGER NOT NULL, img_url TEXT NOT NULL,
    PRIMARY KEY (part_num, color_id));
CREATE TABLE IF NOT EXISTS set_parts (
    set_num TEXT NOT NULL REFERENCES sets(set_num),
    part_num TEXT NOT NULL, color_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
    PRIMARY KEY (set_num, part_num, color_id));
CREATE TABLE IF NOT EXISTS owned_sets (
    set_num TEXT PRIMARY KEY REFERENCES sets(set_num), quantity INTEGER NOT NULL,
    original INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS loose_bricks (
    part_num TEXT NOT NULL, color_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
    PRIMARY KEY (part_num, color_id));
CREATE INDEX IF NOT EXISTS idx_parts_cat ON parts(part_cat_id);
CREATE INDEX IF NOT EXISTS idx_sets_theme ON sets(theme_id);
CREATE INDEX IF NOT EXISTS idx_set_parts_colour ON set_parts(color_id, part_num);
"""


DIMENSIONS = re.compile(r"\d+(?:\s*x\s*\d+)+", re.I)


class UnknownSet(LookupError):
    pass


class NotOwned(LookupError):
    pass


def connect(path, **kwargs) -> sqlite3.Connection:
    conn = sqlite3.connect(path, **kwargs)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    upgrade(conn)
    return conn


def upgrade(conn) -> None:
    """Add columns that databases created by earlier versions lack. Only ever adds."""
    if "original" not in {r["name"] for r in conn.execute("PRAGMA table_info(owned_sets)")}:
        with conn:
            conn.execute("ALTER TABLE owned_sets ADD COLUMN original INTEGER NOT NULL DEFAULT 1")


def normalise_set_num(set_num: str) -> str:
    set_num = set_num.strip()
    return set_num if "-" in set_num else f"{set_num}-1"


def _true(value: str) -> bool:
    return value.strip().lower() in ("t", "true", "1")


def _rows(directory: Path, name: str):
    for candidate, opener in ((name, open), (name + ".gz", gzip.open)):
        path = directory / candidate
        if path.exists():
            with opener(path, "rt", newline="", encoding="utf-8") as f:
                yield from csv.DictReader(f)
            return
    raise FileNotFoundError(f"{name}(.gz) not found in {directory}")


def import_themes(conn: sqlite3.Connection, directory) -> None:
    """Load Rebrickable themes with each one's root theme and full "A / B" path.

    Additive: it only fills the themes table and never touches your collection.
    """
    by_id = {int(r["id"]): r for r in _rows(Path(directory), "themes.csv")}

    def walk(theme_id: int) -> tuple[int, str]:
        names, current = [], theme_id
        while True:
            row = by_id[current]
            names.append(row["name"])
            if not row["parent_id"]:
                return current, " / ".join(reversed(names))
            current = int(row["parent_id"])

    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO themes VALUES (?,?,?,?,?)",
            ((i, r["name"], int(r["parent_id"]) if r["parent_id"] else None, *walk(i))
             for i, r in by_id.items()),
        )


def import_rebrickable(conn: sqlite3.Connection, directory) -> None:
    """Load Rebrickable CSV dumps. Minifig inventories and spare parts are skipped."""
    directory = Path(directory)
    import_themes(conn, directory)
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO colors VALUES (?,?,?,?)",
            ((r["id"], r["name"], r["rgb"], _true(r["is_trans"]))
             for r in _rows(directory, "colors.csv")),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO part_categories VALUES (?,?)",
            ((r["id"], r["name"]) for r in _rows(directory, "part_categories.csv")),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO parts (part_num, name, part_cat_id, part_material) VALUES (?,?,?,?)",
            ((r["part_num"], r["name"], r["part_cat_id"], r["part_material"])
             for r in _rows(directory, "parts.csv")),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO sets VALUES (?,?,?,?,?,?)",
            ((r["set_num"], r["name"], r["year"], r["theme_id"], r["num_parts"], r["img_url"] or None)
             for r in _rows(directory, "sets.csv")
             if not r["set_num"].startswith("fig-")),
        )
        set_ids: dict[str, tuple[int, int]] = {}  # set_num -> (version, inventory_id)
        for r in _rows(directory, "inventories.csv"):
            version = int(r["version"])
            best = set_ids.get(r["set_num"])
            if best is None or version < best[0]:
                set_ids[r["set_num"]] = (version, int(r["id"]))
        inv_to_set = {
            inv: s for s, (_, inv) in set_ids.items() if not s.startswith("fig-")
        }
        conn.execute("DELETE FROM set_parts")
        conn.execute("DELETE FROM part_images")
        part_rows = [
            r for r in _rows(directory, "inventory_parts.csv")
            if int(r["inventory_id"]) in inv_to_set
        ]
        conn.executemany(
            "INSERT INTO set_parts VALUES (?,?,?,?) "
            "ON CONFLICT DO UPDATE SET quantity = quantity + excluded.quantity",
            ((inv_to_set[int(r["inventory_id"])], r["part_num"],
              int(r["color_id"]), int(r["quantity"]))
             for r in part_rows if not _true(r["is_spare"])),
        )
        conn.executemany(
            "INSERT OR IGNORE INTO part_images VALUES (?,?,?)",
            ((r["part_num"], int(r["color_id"]), r["img_url"])
             for r in part_rows if r["img_url"]),
        )
        conn.execute("DROP TABLE IF EXISTS temp.pop")
        conn.execute("CREATE TEMP TABLE pop AS SELECT part_num, COUNT(DISTINCT set_num) AS n "
                     "FROM set_parts GROUP BY part_num")
        conn.execute("CREATE UNIQUE INDEX temp.pop_idx ON pop(part_num)")
        conn.execute("UPDATE parts SET popularity = "
                     "COALESCE((SELECT n FROM temp.pop WHERE pop.part_num = parts.part_num), 0)")


def find_set(conn, set_num: str):
    return conn.execute(
        "SELECT * FROM sets WHERE set_num = ?", (normalise_set_num(set_num),)
    ).fetchone()


def set_requirements(conn, set_num: str) -> Counter:
    rows = conn.execute(
        "SELECT part_num, color_id, quantity FROM set_parts WHERE set_num = ?",
        (normalise_set_num(set_num),),
    )
    return Counter({(r["part_num"], r["color_id"]): r["quantity"] for r in rows})


def owned_quantity(conn, set_num: str) -> int:
    row = conn.execute(
        "SELECT quantity FROM owned_sets WHERE set_num = ?", (normalise_set_num(set_num),)
    ).fetchone()
    return row["quantity"] if row else 0


def add_owned_set(conn, set_num: str, quantity: int = 1) -> None:
    found = find_set(conn, set_num)
    if found is None:
        raise UnknownSet(set_num)
    with conn:
        conn.execute(
            "INSERT INTO owned_sets (set_num, quantity) VALUES (?,?) "
            "ON CONFLICT DO UPDATE SET quantity = quantity + excluded.quantity",
            (found["set_num"], quantity),
        )


def is_original(conn, set_num: str) -> bool:
    row = conn.execute(
        "SELECT original FROM owned_sets WHERE set_num = ?", (normalise_set_num(set_num),)
    ).fetchone()
    if row is None:
        raise NotOwned(set_num)
    return bool(row["original"])


def set_original(conn, set_num: str, original: bool) -> None:
    with conn:
        changed = conn.execute(
            "UPDATE owned_sets SET original = ? WHERE set_num = ?",
            (int(original), normalise_set_num(set_num)),
        ).rowcount
    if not changed:
        raise NotOwned(set_num)


def add_loose_bricks(conn, part_num: str, color_id: int, quantity: int) -> None:
    with conn:
        conn.execute(
            "INSERT INTO loose_bricks VALUES (?,?,?) "
            "ON CONFLICT DO UPDATE SET quantity = quantity + excluded.quantity",
            (part_num, color_id, quantity),
        )


# CROSS JOIN pins the join order: start from the few owned sets and look their
# parts up by primary key. Left to itself the planner scans all of set_parts.
OWNED_SET_PARTS_SQL = (
    "SELECT sp.part_num, sp.color_id, SUM(sp.quantity * os.quantity) AS qty "
    "FROM owned_sets os CROSS JOIN set_parts sp ON sp.set_num = os.set_num "
    "GROUP BY sp.part_num, sp.color_id"
)


def owned_inventory(conn, loose_only: bool = False) -> Counter:
    """Everything owned; with loose_only, just the bricks not locked in built sets."""
    total = Counter()
    for r in [] if loose_only else conn.execute(OWNED_SET_PARTS_SQL):
        total[(r["part_num"], r["color_id"])] += r["qty"]
    for r in conn.execute("SELECT part_num, color_id, quantity FROM loose_bricks"):
        total[(r["part_num"], r["color_id"])] += r["quantity"]
    return total


def can_build(conn, set_num: str, ignore_colour: bool = False,
              loose_only: bool = False) -> SetCheck:
    if find_set(conn, set_num) is None:
        raise UnknownSet(set_num)
    return check_set(
        set_requirements(conn, set_num), owned_inventory(conn, loose_only), ignore_colour
    )


def part_image(conn, part_num: str, color_id: int) -> str | None:
    row = conn.execute(
        "SELECT img_url FROM part_images WHERE part_num = ? "
        "ORDER BY color_id = ? DESC LIMIT 1",
        (part_num, color_id),
    ).fetchone()
    return row["img_url"] if row else None


def remove_owned_set(conn, set_num: str, all_copies: bool = False) -> None:
    set_num = normalise_set_num(set_num)
    with conn:
        if all_copies:
            conn.execute("DELETE FROM owned_sets WHERE set_num = ?", (set_num,))
        else:
            conn.execute(
                "UPDATE owned_sets SET quantity = quantity - 1 WHERE set_num = ?",
                (set_num,),
            )
            conn.execute("DELETE FROM owned_sets WHERE quantity <= 0")


def set_loose_quantity(conn, part_num: str, color_id: int, quantity: int) -> None:
    with conn:
        if quantity <= 0:
            conn.execute(
                "DELETE FROM loose_bricks WHERE part_num = ? AND color_id = ?",
                (part_num, color_id),
            )
        else:
            conn.execute(
                "INSERT INTO loose_bricks VALUES (?,?,?) "
                "ON CONFLICT DO UPDATE SET quantity = excluded.quantity",
                (part_num, color_id, quantity),
            )


def search_parts(conn, q: str = "", category: int | None = None,
                 color: int | None = None, limit: int = 60, offset: int = 0):
    where, args = [], []
    for dims in DIMENSIONS.findall(q):
        parts = [int(n) for n in re.split(r"\s*x\s*", dims, flags=re.I)]
        if len(parts) == 2:
            parts.sort()  # Rebrickable names put the smaller side first
        where.append("p.name LIKE ?")
        args.append("%" + " x ".join(map(str, parts)) + "%")
    q = DIMENSIONS.sub(" ", q)
    for word in q.split():
        where.append("(p.name LIKE ? OR p.part_num LIKE ?)")
        args += [f"%{word}%", f"{word}%"]
    if category is not None:
        where.append("p.part_cat_id = ?")
        args.append(category)
    if color is not None:
        where.append("EXISTS (SELECT 1 FROM set_parts sp "
                     "WHERE sp.part_num = p.part_num AND sp.color_id = ?)")
        args.append(color)
    sql = (
        "SELECT p.part_num, p.name, p.part_cat_id AS category_id, "
        "c.name AS category, "
        "(SELECT img_url FROM part_images i WHERE i.part_num = p.part_num "
        "ORDER BY i.color_id = ? DESC LIMIT 1) AS img_url "
        "FROM parts p LEFT JOIN part_categories c ON c.id = p.part_cat_id "
        + ("WHERE " + " AND ".join(where) if where else "")
        + " ORDER BY p.part_num = ? DESC, p.popularity DESC, p.part_num LIMIT ? OFFSET ?"
    )
    return conn.execute(
        sql, [color if color is not None else -1, *args, q.strip(), limit, offset]
    ).fetchall()


def search_sets(conn, q: str, limit: int = 12):
    """Find sets by number or name; real word matches rank above substrings."""
    words = q.split()
    if not words:
        return []
    where, word_hits, args, hit_args = [], [], [], []
    for w in words:
        where.append("(set_num LIKE ? OR name LIKE ?)")
        args += [f"{w}%", f"%{w}%"]
        word_hits.append("(name LIKE ? OR name LIKE ? OR name LIKE ?)")
        hit_args += [f"{w}%", f"% {w}%", f"%-{w}%"]
    rank = (
        "CASE WHEN set_num = ? THEN 0 WHEN set_num LIKE ? THEN 1 "
        f"WHEN {' AND '.join(word_hits)} THEN 2 ELSE 3 END"
    )
    return conn.execute(
        "SELECT set_num, name, year, num_parts, img_url FROM sets "
        f"WHERE {' AND '.join(where)} "
        f"ORDER BY {rank}, num_parts = 0, year DESC LIMIT ?",
        [*args, normalise_set_num(q) if len(words) == 1 else "", f"{q.strip()}%",
         *hit_args, limit],
    ).fetchall()


def buildable_sets(conn, min_completion: float = 0.5, limit: int = 50,
                   min_parts: int = 1, exclude_owned: bool = False,
                   min_kinds: int = 1, loose_only: bool = False):
    """Rank every set by how much of it the current inventory covers (exact colour)."""
    conn.execute("DROP TABLE IF EXISTS temp.owned")
    conn.execute("CREATE TEMP TABLE owned (part_num TEXT, color_id INT, qty INT, "
                 "PRIMARY KEY (part_num, color_id))")
    conn.executemany(
        "INSERT INTO temp.owned VALUES (?,?,?)",
        ((p, c, q) for (p, c), q in owned_inventory(conn, loose_only).items()),
    )
    return conn.execute(
        "SELECT sp.set_num, s.name, s.year, s.img_url, SUM(sp.quantity) AS required, "
        "SUM(MIN(sp.quantity, COALESCE(o.qty, 0))) AS have, COUNT(*) AS kinds, "
        "SUM(MIN(sp.quantity, COALESCE(o.qty, 0))) * 1.0 / SUM(sp.quantity) AS completion, "
        "EXISTS (SELECT 1 FROM owned_sets os WHERE os.set_num = sp.set_num) AS owned "
        "FROM set_parts sp JOIN sets s USING (set_num) "
        "LEFT JOIN temp.owned o ON o.part_num = sp.part_num AND o.color_id = sp.color_id "
        + ("WHERE sp.set_num NOT IN (SELECT set_num FROM owned_sets) " if exclude_owned else "")
        + "GROUP BY sp.set_num HAVING have > 0 AND required >= ? AND kinds >= ? AND completion >= ? "
        "ORDER BY completion DESC, required DESC LIMIT ?",
        (min_parts, min_kinds, min_completion, limit),
    ).fetchall()


def series_overview(conn):
    """Series (top-level themes) in which at least one set is owned, with set counts.

    Only sets that have parts data count, so unreleased placeholders and books
    don't inflate the number of "missing" sets.
    """
    return conn.execute(
        "SELECT root.id, root.name, "
        "COUNT(DISTINCT CASE WHEN o.set_num IS NOT NULL THEN s.set_num END) AS owned, "
        "COUNT(DISTINCT s.set_num) AS total "
        "FROM sets s JOIN themes t ON t.id = s.theme_id "
        "JOIN themes root ON root.id = t.root_id "
        "LEFT JOIN owned_sets o ON o.set_num = s.set_num "
        "WHERE s.num_parts > 0 "
        "GROUP BY root.id HAVING owned > 0 ORDER BY owned DESC, root.name"
    ).fetchall()


def series_sets(conn, root_id: int, theme_id: int | None = None,
                include_empty: bool = False):
    """Every set of a series, with how many copies of each are owned (0 = a gap)."""
    where, args = ["t.root_id = ?"], [root_id]
    if theme_id is not None:
        where.append("s.theme_id = ?")
        args.append(theme_id)
    if not include_empty:
        where.append("s.num_parts > 0")
    return conn.execute(
        "SELECT s.set_num, s.name, s.year, s.num_parts, s.img_url, s.theme_id, "
        "t.path AS theme, COALESCE(o.quantity, 0) AS owned "
        "FROM sets s JOIN themes t ON t.id = s.theme_id "
        "LEFT JOIN owned_sets o ON o.set_num = s.set_num "
        f"WHERE {' AND '.join(where)} ORDER BY s.year DESC, s.set_num DESC",
        args,
    ).fetchall()


def series_themes(conn, root_id: int, include_empty: bool = False):
    """The sub-themes of a series that have sets, with owned/total counts."""
    return conn.execute(
        "SELECT t.id, t.path, "
        "COUNT(DISTINCT CASE WHEN o.set_num IS NOT NULL THEN s.set_num END) AS owned, "
        "COUNT(DISTINCT s.set_num) AS total "
        "FROM sets s JOIN themes t ON t.id = s.theme_id "
        "LEFT JOIN owned_sets o ON o.set_num = s.set_num "
        f"WHERE t.root_id = ? {'' if include_empty else 'AND s.num_parts > 0'} "
        "GROUP BY t.id ORDER BY t.path",
        (root_id,),
    ).fetchall()


COLOURS_SQL = """
    SELECT c.id, c.name, c.rgb, c.is_trans,
           c.is_trans OR COALESCE(u.last_year >= (SELECT MAX(s.year) FROM sets s
                                    WHERE EXISTS (SELECT 1 FROM set_parts sp WHERE sp.set_num = s.set_num)) - 1,
                    0) AS featured
    FROM colors c
    LEFT JOIN (SELECT sp.color_id, MAX(s.year) AS last_year
               FROM set_parts sp JOIN sets s USING (set_num) GROUP BY sp.color_id) u
         ON u.color_id = c.id
    WHERE c.id >= 0 ORDER BY c.name"""


def colours(conn) -> list[dict]:
    """Colours with a `featured` flag: transparent, or used by a set from the last two catalogue years."""
    return [{**dict(r), "featured": bool(r["featured"])} for r in conn.execute(COLOURS_SQL)]
