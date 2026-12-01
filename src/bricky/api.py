import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from bricky import store

STATIC = Path(__file__).parent / "static"


class AddSet(BaseModel):
    set_num: str
    quantity: int = Field(default=1, ge=1)
    allow_duplicate: bool = False  # must be true to add a set that is already owned


class AddLoose(BaseModel):
    part_num: str
    color_id: int
    quantity: int = Field(ge=1)


class Originality(BaseModel):
    original: bool


class Quantity(BaseModel):
    quantity: int = Field(ge=0)


def create_app(conn: sqlite3.Connection) -> FastAPI:
    app = FastAPI(title="Bricky")

    def rows(cursor_rows):
        return [dict(r) for r in cursor_rows]

    def colour_lookup() -> dict[int, sqlite3.Row]:
        return {r["id"]: r for r in conn.execute("SELECT * FROM colors")}

    def part_names(part_nums) -> dict[str, str]:
        part_nums = list(part_nums)
        found = {}
        for i in range(0, len(part_nums), 500):
            chunk = part_nums[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                f"SELECT part_num, name FROM parts WHERE part_num IN ({marks})", chunk
            ):
                found[r["part_num"]] = r["name"]
        return found

    def brick_lines(counter):
        colours = colour_lookup()
        names = part_names({p for p, _ in counter})
        lines = []
        for (part, colour), needed in sorted(counter.items()):
            c = colours.get(colour)
            line = {
                "part_num": part, "part_name": names.get(part, part),
                "color_id": colour,
                "color_name": c["name"] if c else str(colour),
                "rgb": c["rgb"] if c else "888888",
                "is_trans": bool(c["is_trans"]) if c else False,
                "img_url": store.part_image(conn, part, colour),
            }
            lines.append(line)
        return lines

    colour_list = store.colours(conn)  # a slow scan, and the catalogue never changes while running

    @app.get("/api/colors")
    def colors():
        return colour_list

    @app.get("/api/categories")
    def categories():
        return rows(conn.execute("SELECT id, name FROM part_categories ORDER BY name"))

    @app.get("/api/parts")
    def parts(q: str = "", category: int | None = None, color: int | None = None,
              limit: int = 60, offset: int = 0):
        return rows(store.search_parts(conn, q, category, color, min(limit, 200), offset))

    @app.get("/api/sets")
    def sets(q: str):
        return rows(store.search_sets(conn, q)) if q.strip() else []

    @app.get("/api/collection")
    def collection():
        owned_sets = rows(conn.execute(
            "SELECT s.set_num, s.name, s.year, s.num_parts, s.img_url, o.quantity, "
            "o.original "
            "FROM owned_sets o JOIN sets s USING (set_num) ORDER BY s.name"))
        loose_counter = {
            (r["part_num"], r["color_id"]): r["quantity"]
            for r in conn.execute("SELECT * FROM loose_bricks")}
        loose = brick_lines(loose_counter)
        for line in loose:
            line["quantity"] = loose_counter[(line["part_num"], line["color_id"])]
        loose.sort(key=lambda l: (l["part_name"], l["color_name"]))
        for s in owned_sets:
            s["original"] = bool(s["original"])
        return {
            "sets": owned_sets, "loose": loose,
            "total_bricks": sum(store.owned_inventory(conn).values()),
            "loose_total": sum(loose_counter.values()),
        }

    @app.post("/api/collection/sets")
    def add_set(body: AddSet):
        found = store.find_set(conn, body.set_num)
        if found is None:
            raise HTTPException(404, f"Set {body.set_num} not found")
        owned = store.owned_quantity(conn, found["set_num"])
        if owned and not body.allow_duplicate:
            raise HTTPException(409, {"code": "already_owned", "quantity": owned,
                                      "name": found["name"]})
        store.add_owned_set(conn, found["set_num"], body.quantity)
        return {"ok": True}

    @app.put("/api/collection/sets/{set_num}")
    def mark_set(set_num: str, body: Originality):
        try:
            store.set_original(conn, set_num, body.original)
        except store.NotOwned:
            raise HTTPException(404, f"Set {set_num} is not in your collection")
        return {"ok": True}

    @app.delete("/api/collection/sets/{set_num}")
    def remove_set(set_num: str, all_copies: bool = False):
        store.remove_owned_set(conn, set_num, all_copies)
        return {"ok": True}

    @app.post("/api/collection/loose")
    def add_loose(body: AddLoose):
        store.add_loose_bricks(conn, body.part_num, body.color_id, body.quantity)
        return {"ok": True}

    @app.put("/api/collection/loose/{part_num}/{color_id}")
    def set_loose(part_num: str, color_id: int, body: Quantity):
        store.set_loose_quantity(conn, part_num, color_id, body.quantity)
        return {"ok": True}

    @app.get("/api/check/{set_num}")
    def check(set_num: str, ignore_colour: bool = False, loose_only: bool = False):
        try:
            result = store.can_build(conn, set_num, ignore_colour, loose_only)
        except store.UnknownSet:
            raise HTTPException(404, f"Set {set_num} not found")
        required = store.set_requirements(conn, set_num)
        lines = brick_lines(result.missing)
        for line in lines:
            key = (line["part_num"], line["color_id"])
            line["needed"] = required[key]
            line["short"] = result.missing[key]
            line["have"] = required[key] - result.missing[key]
        lines.sort(key=lambda l: -l["short"])
        return {
            "set": dict(store.find_set(conn, set_num)),
            "buildable": result.buildable,
            "completion": round(result.completion, 4),
            "required_total": result.required_total,
            "missing_total": result.missing_total,
            "missing": lines,
        }

    @app.get("/api/discover")
    def discover(min_completion: float = 0.5, min_parts: int = 20,
                 limit: int = 40, exclude_owned: bool = False,
                 min_kinds: int = 1, loose_only: bool = False):
        return rows(store.buildable_sets(
            conn, min_completion, limit, min_parts, exclude_owned, min_kinds,
            loose_only))

    @app.get("/api/series")
    def series():
        return rows(store.series_overview(conn))

    @app.get("/api/series/{root_id}/sets")
    def series_page(root_id: int, theme: int | None = None,
                    include_empty: bool = False):
        root = conn.execute(
            "SELECT id, name FROM themes WHERE id = ? AND id = root_id", (root_id,)
        ).fetchone()
        if root is None:
            raise HTTPException(404, f"Series {root_id} not found")
        return {
            "series": dict(root),
            "themes": rows(store.series_themes(conn, root_id, include_empty)),
            "sets": rows(store.series_sets(conn, root_id, theme, include_empty)),
        }

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return app
