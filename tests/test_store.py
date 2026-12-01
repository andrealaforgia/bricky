from collections import Counter

import pytest

from bricky import store

FILES = {
    "colors.csv": "id,name,rgb,is_trans\n4,Red,C91A09,False\n1,Blue,0055BF,True\n",
    "part_categories.csv": "id,name\n11,Bricks\n14,Plates\n",
    "parts.csv": (
        "part_num,name,part_cat_id,part_material\n"
        "3001,Brick 2 x 4,11,Plastic\n3024,Plate 1 x 1,14,Plastic\n"
        "1000pr0001,Brick 2 x 4 with Print,11,Plastic\n3040b,Brick Sloped 45° 2 x 1,11,Plastic\n"
    ),
    "sets.csv": (
        "set_num,name,year,theme_id,num_parts,img_url\n"
        "1000-1,Tiny Set,2020,1,5,http://img/set.jpg\nfig-000001,A Minifig,2020,1,2,\n"
        "2000-1,ECTO-1,2020,3,300,\n3000-1,Collector's Edition,2026,2,300,\n4000-1,Ecto Unreleased,2027,1,0,\n"
    ),
    "themes.csv": "id,name,parent_id\n1,Technic,\n2,Star Wars,\n3,Competition,1\n",
    "inventories.csv": "id,version,set_num\n1,1,1000-1\n2,2,1000-1\n3,1,fig-000001\n",
    "inventory_parts.csv": (
        "inventory_id,part_num,color_id,quantity,is_spare,img_url\n"
        "1,3001,4,2,False,http://img/3001-4.jpg\n1,3024,1,3,False,\n1,3024,4,1,True,\n"
        "2,3001,4,99,False,\n"
        "3,3001,1,7,False,\n"
    ),
}


@pytest.fixture
def conn(tmp_path):
    for name, text in FILES.items():
        (tmp_path / name).write_text(text)
    c = store.connect(":memory:")
    store.import_rebrickable(c, tmp_path)
    return c


def test_set_requirements_use_first_version_and_skip_spares(conn):
    assert store.set_requirements(conn, "1000-1") == Counter(
        {("3001", 4): 2, ("3024", 1): 3}
    )


def test_minifig_inventories_are_not_imported_as_sets(conn):
    assert store.set_requirements(conn, "fig-000001") == Counter()
    assert store.find_set(conn, "fig-000001") is None


def test_set_number_without_suffix_defaults_to_version_one(conn):
    assert store.find_set(conn, "1000")["name"] == "Tiny Set"


def test_inventory_sums_owned_sets_and_loose_bricks(conn):
    store.add_owned_set(conn, "1000", quantity=2)
    store.add_loose_bricks(conn, "3001", 4, 1)
    store.add_loose_bricks(conn, "3001", 4, 2)

    assert store.owned_inventory(conn) == Counter(
        {("3001", 4): 4 + 3, ("3024", 1): 6}
    )


def test_adding_unknown_set_is_rejected(conn):
    with pytest.raises(store.UnknownSet):
        store.add_owned_set(conn, "9999-1")


def test_can_build_uses_whole_inventory(conn):
    store.add_loose_bricks(conn, "3001", 4, 2)

    result = store.can_build(conn, "1000-1")

    assert result.missing == Counter({("3024", 1): 3})


def test_imports_colour_transparency_and_images(conn):
    blue = conn.execute("SELECT * FROM colors WHERE id = 1").fetchone()
    assert blue["is_trans"] == 1
    assert conn.execute("SELECT is_trans FROM colors WHERE id = 4").fetchone()[0] == 0
    assert store.find_set(conn, "1000")["img_url"] == "http://img/set.jpg"
    assert store.part_image(conn, "3001", 4) == "http://img/3001-4.jpg"
    assert store.part_image(conn, "3001", 1) == "http://img/3001-4.jpg"  # falls back to any colour


def test_remove_set_and_adjust_loose_bricks(conn):
    store.add_owned_set(conn, "1000", quantity=2)
    store.remove_owned_set(conn, "1000")
    assert store.owned_inventory(conn) == Counter({("3001", 4): 2, ("3024", 1): 3})
    store.remove_owned_set(conn, "1000")
    assert store.owned_inventory(conn) == Counter()

    store.add_loose_bricks(conn, "3001", 4, 5)
    store.set_loose_quantity(conn, "3001", 4, 2)
    assert store.owned_inventory(conn) == Counter({("3001", 4): 2})
    store.set_loose_quantity(conn, "3001", 4, 0)
    assert store.owned_inventory(conn) == Counter()


def test_search_parts_filters_by_text_category_and_colour(conn):
    names = lambda **kw: {p["part_num"] for p in store.search_parts(conn, **kw)}
    assert names() == {"3001", "3024", "1000pr0001", "3040b"}
    assert names(q="2 x 4") == {"3001", "1000pr0001"}
    assert names(q="4 x 2") == {"3001", "1000pr0001"}  # dimensions match as a phrase
    assert names(q="brick 2 x 4") == {"3001", "1000pr0001"}  # not "45° 2 x 1"
    assert names(category=14) == {"3024"}
    assert names(color=1) == {"3024"}  # only appears in blue in a real set


def test_search_ranks_popular_parts_and_exact_numbers_first(conn):
    ranked = lambda q: [p["part_num"] for p in store.search_parts(conn, q=q)]
    assert ranked("brick") == ["3001", "1000pr0001", "3040b"]  # used in a set beats unused
    assert ranked("1000pr0001")[0] == "1000pr0001"


def test_buildable_sets_ranks_by_completion(conn):
    store.add_loose_bricks(conn, "3001", 4, 2)

    ranked = store.buildable_sets(conn, min_completion=0.1)

    assert [(r["set_num"], round(r["completion"], 2)) for r in ranked] == [("1000-1", 0.4)]


def test_buildable_sets_can_skip_sets_already_owned(conn):
    store.add_owned_set(conn, "1000")

    assert [r["set_num"] for r in store.buildable_sets(conn, min_completion=0.1)] == ["1000-1"]
    assert store.buildable_sets(conn, min_completion=0.1, exclude_owned=True) == []


def test_buildable_sets_can_require_variety_of_part_kinds(conn):
    store.add_loose_bricks(conn, "3001", 4, 2)  # tiny set has 2 kinds of part

    assert store.buildable_sets(conn, min_completion=0.1, min_kinds=2)
    assert store.buildable_sets(conn, min_completion=0.1, min_kinds=3) == []


def test_set_search_prefers_real_word_matches_over_substrings(conn):
    found = lambda q: [s["set_num"] for s in store.search_sets(conn, q)]
    # "ecto" is inside "Collector's", but a name that starts with the word wins
    assert found("ecto") == ["2000-1", "4000-1", "3000-1"]
    assert found("ecto 1") == ["2000-1"]  # every word must match
    assert found("2000") == ["2000-1"]
    assert found("2000-1") == ["2000-1"]


def test_set_search_puts_sets_with_no_parts_after_those_with_parts(conn):
    assert [s["set_num"] for s in store.search_sets(conn, "ecto")][:2] == ["2000-1", "4000-1"]


def test_loose_only_inventory_ignores_bricks_inside_owned_sets(conn):
    store.add_owned_set(conn, "1000")
    store.add_loose_bricks(conn, "3001", 4, 1)

    assert store.owned_inventory(conn, loose_only=True) == Counter({("3001", 4): 1})
    assert store.owned_inventory(conn)[("3024", 1)] == 3


def test_can_build_with_loose_bricks_only(conn):
    store.add_owned_set(conn, "1000")  # a built set must not count

    assert store.can_build(conn, "1000-1").buildable
    assert not store.can_build(conn, "1000-1", loose_only=True).buildable


def test_buildable_sets_with_loose_bricks_only(conn):
    store.add_owned_set(conn, "1000")
    assert store.buildable_sets(conn, min_completion=0.1, loose_only=True) == []
    store.add_loose_bricks(conn, "3001", 4, 2)
    found = store.buildable_sets(conn, min_completion=0.1, loose_only=True)
    assert [(r["set_num"], round(r["completion"], 2)) for r in found] == [("1000-1", 0.4)]


def test_owned_inventory_looks_up_only_owned_sets_instead_of_scanning_the_catalogue(conn):
    plan = " ".join(str(tuple(r)) for r in conn.execute("EXPLAIN QUERY PLAN " + store.OWNED_SET_PARTS_SQL))

    assert "SCAN sp" not in plan  # a full scan of set_parts took ~1s on the real catalogue
    assert "SEARCH sp" in plan


def test_themes_know_their_root_and_full_path(conn):
    rows = {r["id"]: (r["root_id"], r["path"]) for r in conn.execute("SELECT * FROM themes")}
    assert rows[1] == (1, "Technic")
    assert rows[3] == (1, "Technic / Competition")


def test_series_overview_lists_only_series_with_an_owned_set_and_counts_sets_with_parts(conn):
    store.add_owned_set(conn, "1000", quantity=2)  # two copies still count as one set

    assert [dict(r) for r in store.series_overview(conn)] == [
        {"id": 1, "name": "Technic", "owned": 1, "total": 2}  # 1000-1 and 2000-1; 4000-1 has no parts
    ]


def test_series_sets_shows_owned_and_missing_sets_of_the_same_series(conn):
    store.add_owned_set(conn, "1000", quantity=2)

    sets = {r["set_num"]: (r["owned"], r["theme"]) for r in store.series_sets(conn, 1)}

    assert sets == {"1000-1": (2, "Technic"), "2000-1": (0, "Technic / Competition")}


def test_series_sets_can_include_sets_without_parts_or_narrow_to_a_sub_theme(conn):
    nums = lambda **kw: [r["set_num"] for r in store.series_sets(conn, 1, **kw)]
    assert nums(include_empty=True) == ["4000-1", "2000-1", "1000-1"]  # newest year first
    assert nums(theme_id=3) == ["2000-1"]


def test_series_themes_lists_sub_themes_with_counts(conn):
    store.add_owned_set(conn, "2000")

    assert [(r["path"], r["owned"], r["total"]) for r in store.series_themes(conn, 1)] == [
        ("Technic", 0, 1), ("Technic / Competition", 1, 1)]


def test_colours_are_featured_when_recent_or_transparent(conn):
    conn.executemany("INSERT INTO colors VALUES (?,?,?,?)",
                     [(9, "Old Grey", "999999", 0), (10, "Never Used", "123456", 0),
                      (11, "Old Trans", "AABBCC", 1)])
    conn.execute("INSERT INTO sets (set_num, name, year, theme_id, num_parts) "
                 "VALUES ('5000-1', 'Ancient', 2005, 1, 1)")
    conn.execute("INSERT INTO set_parts VALUES ('5000-1', '3001', 9, 1)")

    featured = {c["name"]: c["featured"] for c in store.colours(conn)}

    assert featured == {"Red": True, "Blue": True, "Old Trans": True,
                        "Old Grey": False, "Never Used": False}


def test_owned_sets_are_original_until_marked_otherwise(conn):
    store.add_owned_set(conn, "1000")
    assert store.is_original(conn, "1000") is True

    store.set_original(conn, "1000", False)
    assert store.is_original(conn, "1000") is False
    assert store.owned_inventory(conn) == Counter({("3001", 4): 2, ("3024", 1): 3})  # bricks still count

    store.set_original(conn, "1000", True)
    assert store.is_original(conn, "1000") is True


def test_marking_a_set_you_do_not_own_is_rejected(conn):
    with pytest.raises(store.NotOwned):
        store.set_original(conn, "1000", False)


def test_adding_another_copy_keeps_the_not_original_mark(conn):
    store.add_owned_set(conn, "1000")
    store.set_original(conn, "1000", False)
    store.add_owned_set(conn, "1000")

    assert store.is_original(conn, "1000") is False


def test_a_database_from_before_the_flag_existed_is_upgraded_without_losing_sets(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE owned_sets (set_num TEXT PRIMARY KEY, quantity INTEGER NOT NULL);"
                      "INSERT INTO owned_sets VALUES ('1000-1', 3);")
    old.commit(); old.close()

    c = store.connect(path)

    assert [tuple(r) for r in c.execute("SELECT set_num, quantity, original FROM owned_sets")] == [("1000-1", 3, 1)]
