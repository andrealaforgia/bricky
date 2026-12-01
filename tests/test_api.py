import pytest
from fastapi.testclient import TestClient

from bricky import store
from bricky.api import create_app
from tests.test_store import FILES


@pytest.fixture
def client(tmp_path):
    for name, text in FILES.items():
        (tmp_path / name).write_text(text)
    conn = store.connect(":memory:", check_same_thread=False)
    store.import_rebrickable(conn, tmp_path)
    return TestClient(create_app(conn))


def test_lookup_endpoints(client):
    colours = client.get("/api/colors").json()
    assert {c["name"] for c in colours} == {"Red", "Blue"}
    assert all(c["featured"] for c in colours)
    assert {c["name"] for c in client.get("/api/categories").json()} == {"Bricks", "Plates"}
    assert client.get("/api/sets", params={"q": "tiny"}).json()[0]["set_num"] == "1000-1"
    parts = client.get("/api/parts", params={"q": "2 x 4"}).json()
    assert [p["part_num"] for p in parts] == ["3001", "1000pr0001"]


def test_collection_flow(client):
    assert client.post("/api/collection/sets", json={"set_num": "1000"}).status_code == 200
    assert client.post("/api/collection/sets", json={"set_num": "nope"}).status_code == 404
    client.post("/api/collection/loose",
                json={"part_num": "3001", "color_id": 4, "quantity": 3})

    coll = client.get("/api/collection").json()
    assert coll["sets"][0]["name"] == "Tiny Set"
    assert coll["loose"][0]["color_name"] == "Red"
    assert coll["total_bricks"] == 5 + 3

    client.delete("/api/collection/sets/1000-1")
    client.put("/api/collection/loose/3001/4", json={"quantity": 0})
    coll = client.get("/api/collection").json()
    assert coll["sets"] == [] and coll["loose"] == []


def test_check_reports_missing_with_names_and_colours(client):
    client.post("/api/collection/loose", json={"part_num": "3001", "color_id": 4, "quantity": 2})

    body = client.get("/api/check/1000").json()

    assert body["set"]["name"] == "Tiny Set"
    assert body["buildable"] is False
    assert body["completion"] == 0.4
    assert body["missing"] == [{
        "part_num": "3024", "part_name": "Plate 1 x 1", "color_id": 1,
        "color_name": "Blue", "rgb": "0055BF", "is_trans": True,
        "needed": 3, "have": 0, "short": 3, "img_url": None,
    }]
    assert client.get("/api/check/9999").status_code == 404


def test_discover_lists_closest_sets(client):
    client.post("/api/collection/loose", json={"part_num": "3001", "color_id": 4, "quantity": 2})
    found = client.get("/api/discover", params={"min_completion": 0.1, "min_parts": 1}).json()
    assert found[0]["set_num"] == "1000-1" and found[0]["completion"] == 0.4


def test_discover_can_exclude_owned_sets_and_limit(client):
    client.post("/api/collection/sets", json={"set_num": "1000"})
    params = {"min_completion": 0.1, "min_parts": 1}
    assert len(client.get("/api/discover", params=params).json()) == 1
    assert client.get("/api/discover", params={**params, "exclude_owned": True}).json() == []


def test_discover_accepts_min_kinds(client):
    client.post("/api/collection/loose", json={"part_num": "3001", "color_id": 4, "quantity": 2})
    params = {"min_completion": 0.1, "min_parts": 1}
    assert client.get("/api/discover", params={**params, "min_kinds": 3}).json() == []


def test_loose_only_mode_in_check_discover_and_collection(client):
    client.post("/api/collection/sets", json={"set_num": "1000"})
    client.post("/api/collection/loose", json={"part_num": "3001", "color_id": 4, "quantity": 2})

    assert client.get("/api/check/1000").json()["buildable"] is True
    spare = client.get("/api/check/1000", params={"loose_only": True}).json()
    assert spare["buildable"] is False and spare["completion"] == 0.4
    found = client.get("/api/discover", params={"loose_only": True, "min_completion": 0.1,
                                                "min_parts": 1}).json()
    assert found[0]["completion"] == 0.4
    assert client.get("/api/collection").json()["loose_total"] == 2


def test_series_pages(client):
    client.post("/api/collection/sets", json={"set_num": "1000"})

    overview = client.get("/api/series").json()
    assert overview == [{"id": 1, "name": "Technic", "owned": 1, "total": 2}]

    page = client.get("/api/series/1/sets").json()
    assert page["series"]["name"] == "Technic"
    assert {s["set_num"]: s["owned"] for s in page["sets"]} == {"1000-1": 1, "2000-1": 0}
    assert [t["path"] for t in page["themes"]] == ["Technic", "Technic / Competition"]
    assert client.get("/api/series/1/sets", params={"theme": 3}).json()["sets"][0]["set_num"] == "2000-1"
    assert len(client.get("/api/series/1/sets", params={"include_empty": True}).json()["sets"]) == 3
    assert client.get("/api/series/999/sets").status_code == 404


def test_adding_a_set_already_owned_needs_explicit_confirmation(client):
    copies = lambda: client.get("/api/collection").json()["sets"][0]["quantity"]
    assert client.post("/api/collection/sets", json={"set_num": "1000"}).status_code == 200

    refused = client.post("/api/collection/sets", json={"set_num": "1000"})
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "already_owned", "quantity": 1, "name": "Tiny Set"}
    assert copies() == 1  # the refused request changed nothing

    again = client.post("/api/collection/sets", json={"set_num": "1000-1", "allow_duplicate": True})
    assert again.status_code == 200 and copies() == 2


def test_a_new_set_never_needs_confirmation_even_with_several_copies(client):
    assert client.post("/api/collection/sets", json={"set_num": "1000", "quantity": 2}).status_code == 200


def test_a_set_can_be_marked_as_not_original_and_back(client):
    client.post("/api/collection/sets", json={"set_num": "1000"})
    assert client.get("/api/collection").json()["sets"][0]["original"] is True

    assert client.put("/api/collection/sets/1000-1", json={"original": False}).status_code == 200
    assert client.get("/api/collection").json()["sets"][0]["original"] is False

    client.put("/api/collection/sets/1000-1", json={"original": True})
    assert client.get("/api/collection").json()["sets"][0]["original"] is True


def test_marking_a_set_that_is_not_owned_is_a_404(client):
    assert client.put("/api/collection/sets/1000-1", json={"original": False}).status_code == 404
