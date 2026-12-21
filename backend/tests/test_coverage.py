import pytest
from fastapi.testclient import TestClient
from pyproj import Transformer
from shapely.geometry import box

from helpers import make_settings
from terrapulse.api import create_app

VIEW = {"west": 79.98, "south": 19.98, "east": 80.02, "north": 20.02}


def test_coverage_is_remembered_until_stored_data_changes(tmp_path, monkeypatch):
    S = make_settings(tmp_path)
    app = create_app(S)
    db, grid, groundwater = app.state.db, app.state.svc.grid, app.state.groundwater
    to_grid = Transformer.from_crs(4326, S.grid.crs, always_xy=True)
    first, second = (grid.cell_id(*grid.cell_indices(*to_grid.transform(lon, 20))) for lon in (79.995, 80.01))
    loads = []
    months = {"2020-01"}
    monkeypatch.setattr(groundwater, "coverage_districts", lambda _bounds: loads.append("districts") or [
        (box(79.9, 19.9, 80.1, 20.1), set(months))])
    read_years = db.cell_coverage_years
    monkeypatch.setattr(db, "cell_coverage_years", lambda *args, **kw: loads.append("cells") or read_years(*args, **kw))
    client = TestClient(app)

    def cells():
        response = client.get("/api/coverage", params=VIEW)
        assert response.status_code == 200, response.text
        return {feature["properties"]["cell_id"]: feature["properties"] for feature in response.json()["features"]}

    db.put_cell_product(S.grid.version, first, "2020-01", "hash", "valid", "x", 10000, 500, [], [], 0)
    assert cells()[first]["groundwater_years"] == [2020]
    loaded = len(loads)
    assert cells().keys() == {first}
    assert len(loads) == loaded                         # a repeat request reads nothing again

    db.put_cell_product(S.grid.version, second, "2021-01", "hash", "valid", "x", 10000, 500, [], [], 0)
    found = cells()
    assert found.keys() == {first, second} and found[second]["vegetation_years"] == [2021]

    months.add("2022-03")
    with groundwater.connect() as connection:
        connection.execute("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                           ("State", "District", "CGWB", "2022-03-01", "2022-03-31", "complete", "later"))
    assert cells()[first]["groundwater_years"] == [2020, 2022]

    with db.tx() as connection:
        connection.execute("DELETE FROM cell_products WHERE cell_id=?", (first,))
    assert cells().keys() == {second}


@pytest.mark.parametrize("bounds", [(80, 20, 79, 21), (79, 21, 80, 20)])
def test_coverage_rejects_reversed_bounds(tmp_path, bounds):
    client = TestClient(create_app(make_settings(tmp_path)))
    response = client.get("/api/coverage", params=dict(zip(("west", "south", "east", "north"), bounds)))
    assert response.status_code == 422
