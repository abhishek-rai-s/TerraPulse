from shapely.geometry import box


def test_soil_profile_reconciles_categories_and_unmapped(monkeypatch):
    from terrapulse import soil_aquifer

    monkeypatch.setattr(soil_aquifer, "_transformer", lambda *_: lambda lon, lat: (lon, lat))
    monkeypatch.setattr(soil_aquifer, "load_projected_source", lambda dataset: (
        [
            ({
                "DN": 1,
                "Soil_Texture": "Fine Texture",
                "Description": "Loamy clay ,Clay",
            }, box(0, 0, 0.6, 1)),
            ({
                "DN": 3,
                "Soil_Texture": "Coarse Texture",
                "Description": "Loamy sand, sand",
            }, box(0.6, 0, 1, 1)),
        ],
        [],
    ))

    result = soil_aquifer.analyze_soil(box(0, 0, 1, 1))

    assert result["total_area_sq_km"] == 1e-6
    assert result["mapped_area_sq_km"] == 1e-6
    assert result["unmapped_area_sq_km"] == 0
    assert round(sum(item["area_sq_km"] for item in result["categories"]), 6) == 1e-6


def test_aquifer_profile_preserves_principal_and_major_hierarchy(monkeypatch):
    from terrapulse import soil_aquifer

    monkeypatch.setattr(soil_aquifer, "_transformer", lambda *_: lambda lon, lat: (lon, lat))
    monkeypatch.setattr(soil_aquifer, "load_projected_source", lambda dataset: (
        [
            ({
                "Aquifer": "Alluvium",
                "Sub_Aquifer": "Older Alluvium (Silt/Sand/Gravel/Lithomargic clay)",
            }, box(0, 0, 0.4, 1)),
            ({
                "Aquifer": "Alluvium",
                "Sub_Aquifer": "Younger Alluvium (Clay/Silt/Sand/ Calcareous concr",
            }, box(0.4, 0, 0.7, 1)),
            ({
                "Aquifer": "Unclassified",
                "Sub_Aquifer": "Unclassified",
            }, box(0.7, 0, 1, 1)),
        ],
        [],
    ))

    result = soil_aquifer.analyze_aquifer(box(0, 0, 1, 1))

    alluvium = next(item for item in result["principal_aquifers"] if item["name"] == "Alluvium")
    assert [item["name"] for item in alluvium["major_aquifers"]] == [
        "Older Alluvium (Silt/Sand/Gravel/Lithomargic clay)",
        "Younger Alluvium (Clay/Silt/Sand/ Calcareous concr",
    ]
    assert "Unclassified" not in [item["name"] for item in result["principal_aquifers"]]
    assert "unclassified" in result
