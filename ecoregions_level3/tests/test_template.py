# Copyright 2026 Lincoln Institute of Land Policy
# SPDX-License-Identifier: MIT

import json
import sqlite3
import struct
from pathlib import Path

import pytest
import shapely
from pyshacl import validate
from rdflib import Graph

import template

SHAPE = Graph().parse(Path(__file__).parent / "geoconnex.ttl", format="turtle")


def gpkg_blob(geometry: shapely.Geometry, envelope: bool = False) -> bytes:
    flags = 0b0000_0001  # little endian, no envelope
    extra = b""
    if envelope:
        flags |= 1 << 1
        extra = struct.pack("<4d", *shapely.bounds(geometry))
    header = b"GP" + bytes([0, flags]) + struct.pack("<i", 4326)
    return header + extra + shapely.to_wkb(geometry)


def make_row(**overrides) -> dict:
    row = {
        "fid": 1,
        "geom": gpkg_blob(
            shapely.MultiPolygon(
                [
                    shapely.box(-124.0, 44.0, -123.5, 44.5),
                    shapely.box(-123.0, 44.0, -122.5, 44.5),
                ]
            )
        ),
        "US_L3CODE": "1",
        "US_L3NAME": "Coast Range",
        "NA_L3CODE": "7.1.8",
        "NA_L3NAME": "Coast Range",
        "NA_L2CODE": "7.1",
        "NA_L2NAME": "MARINE WEST COAST FOREST",
        "NA_L1CODE": "7",
        "NA_L1NAME": "MARINE WEST COAST FOREST",
        "L3_KEY": "1  Coast Range",
        "L2_KEY": "7.1  MARINE WEST COAST FOREST",
        "L1_KEY": "7  MARINE WEST COAST FOREST",
        "Shape_Leng": 1.0,
        "Shape_Area": 1.0,
        "geoconnex_pid": "https://geoconnex.us/ecoregions/level_3/1",
    }
    row.update(overrides)
    return row


def lower_keys(row: dict) -> dict:
    return {k.lower(): v for k, v in row.items()}


def write_gpkg(path: Path, rows: list[dict], srs_id: int = 4326) -> None:
    """Write the minimal GeoPackage tables the template reads"""
    columns = list(rows[0])
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE gpkg_geometry_columns (table_name TEXT, srs_id INTEGER)"
        )
        conn.execute(
            "INSERT INTO gpkg_geometry_columns VALUES ('us_eco_l3', ?)", (srs_id,)
        )
        conn.execute(f"CREATE TABLE us_eco_l3 ({', '.join(columns)})")
        conn.executemany(
            f"INSERT INTO us_eco_l3 VALUES ({', '.join('?' * len(columns))})",
            [list(r.values()) for r in rows],
        )


def assert_conforms(doc: dict) -> None:
    graph = Graph().parse(data=json.dumps(doc), format="json-ld")
    conforms, _, report = validate(graph, shacl_graph=SHAPE)
    assert conforms, report


@pytest.mark.parametrize("envelope", [False, True])
def test_gpkg_geometry(envelope: bool):
    point = shapely.Point(-100.5, 40.25)
    assert template.gpkg_geometry(gpkg_blob(point, envelope)).equals(point)


def test_title_case():
    assert (
        template.title_case(" MARINE WEST COAST FOREST ") == "Marine West Coast Forest"
    )
    assert template.title_case("Already Mixed") == "Already Mixed"


def test_row_to_jsonld():
    doc = template.row_to_jsonld(lower_keys(make_row()))
    assert doc["@id"] == "https://geoconnex.us/ecoregions/level_3/1"
    assert doc["schema:name"] == "Coast Range"
    assert doc["schema:identifier"]["schema:value"] == "1"
    assert (
        "Level II Ecoregion 7.1 (Marine West Coast Forest)" in doc["schema:description"]
    )
    geometry = doc["gsp:hasGeometry"]
    assert geometry["@type"].endswith("#MultiPolygon")
    assert geometry["gsp:asWKT"]["@value"].startswith("MULTIPOLYGON (((-124 44")
    assert_conforms(doc)


def test_wkt_rounds_to_precision():
    polygon = shapely.box(-100.123456789, 40.0, -100.0, 40.987654321)
    assert shapely.from_wkt(template.wkt(polygon)).bounds == pytest.approx(
        (-100.1234568, 40.0, -100.0, 40.9876543)
    )


def test_main_orders_by_code(tmp_path, capsys):
    gpkg = tmp_path / "us_eco_l3.gpkg"
    write_gpkg(
        gpkg,
        [
            make_row(fid=1),
            make_row(
                fid=2,
                US_L3CODE="10",
                geoconnex_pid="https://geoconnex.us/ecoregions/level_3/10",
            ),
            make_row(
                fid=3,
                US_L3CODE="2",
                geoconnex_pid="https://geoconnex.us/ecoregions/level_3/2",
            ),
        ],
    )
    template.main(str(gpkg))
    ids = [json.loads(line)["@id"] for line in capsys.readouterr().out.splitlines()]
    assert [i.rsplit("/", 1)[1] for i in ids] == ["1", "2", "10"]


def test_main_rejects_projected_crs(tmp_path):
    gpkg = tmp_path / "us_eco_l3.gpkg"
    write_gpkg(gpkg, [make_row()], srs_id=5070)
    with pytest.raises(ValueError, match="EPSG:4326"):
        template.main(str(gpkg))
