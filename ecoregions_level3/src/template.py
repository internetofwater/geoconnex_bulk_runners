# Copyright 2026 Lincoln Institute of Land Policy
# SPDX-License-Identifier: MIT

"""
Stream Geoconnex EPA Level III ecoregions as newline delimited JSON-LD to stdout.

The source gpkg already holds one WGS84 MultiPolygon row per geoconnex_pid, so
each row is templated directly into one JSON-LD feature.
"""

import argparse
import json
import logging
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import shapely
from shapely.geometry.base import BaseGeometry

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
LOGGER = logging.getLogger(__name__)

DEFAULT_GPKG = "https://github.com/internetofwater/ref_ecoregions/releases/download/v0.0.2/us_eco_l3.gpkg"
TABLE = "us_eco_l3"

# GeoSPARQL WKT defaults to CRS84 lon/lat, which GeoPackage stores as EPSG:4326 x/y
EXPECTED_SRS_ID = 4326

# ~1cm at the equator; trims WKT size without visibly changing the polygons
WKT_PRECISION = 7

CONTEXT = {
    "schema": "https://schema.org/",
    "gsp": "http://www.opengis.net/ont/geosparql#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
}

EPA_ECOREGIONS_URL = "https://www.epa.gov/eco-research/level-iii-and-iv-ecoregions-continental-united-states"

# GeoPackage binary header envelope sizes keyed by the envelope indicator flag
ENVELOPE_BYTES = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}


def gpkg_geometry(blob: bytes) -> BaseGeometry:
    """Decode a GeoPackage geometry blob into a shapely geometry"""
    if blob[:2] != b"GP":
        raise ValueError("Not a GeoPackage geometry blob")
    envelope_indicator = (blob[3] >> 1) & 0b111
    return shapely.from_wkb(blob[8 + ENVELOPE_BYTES[envelope_indicator] :])


def title_case(value: str | None) -> str:
    """The Level I/II names are upper case upstream; 'MARINE WEST COAST FOREST' -> 'Marine West Coast Forest'"""
    name = (value or "").strip()
    return name.title() if name.isupper() else name


def wkt(geometry: BaseGeometry) -> str:
    # Snap to the grid before writing rather than only rounding the WKT text;
    # set_precision keeps the result valid where naive rounding creates
    # self-intersections along narrow coastlines (i.e. Atlantic Coastal Pine Barrens)
    snapped = shapely.set_precision(geometry, 10**-WKT_PRECISION)
    return shapely.to_wkt(snapped, rounding_precision=WKT_PRECISION, trim=True)


def property_value(property_id: str, name: str, value: str) -> dict:
    return {
        "@type": "schema:PropertyValue",
        "schema:propertyID": property_id,
        "schema:name": name,
        "schema:value": value,
    }


def row_to_jsonld(row: dict) -> dict:
    l3_code = str(row["us_l3code"]).strip()
    na_l3_code = (row["na_l3code"] or "").strip()
    na_l2_code = (row["na_l2code"] or "").strip()
    na_l2_name = title_case(row["na_l2name"])
    na_l1_code = (row["na_l1code"] or "").strip()
    na_l1_name = title_case(row["na_l1name"])

    # Geoconnex requires a name
    name = (row["us_l3name"] or "").strip() or f"Level III Ecoregion {l3_code}"

    geometry = gpkg_geometry(row["geom"])
    return {
        "@context": CONTEXT,
        "@id": row["geoconnex_pid"],
        "@type": "schema:Place",
        "schema:name": name,
        "schema:description": (
            f"EPA Level III Ecoregion {l3_code}: {name}. "
            f"Part of North American Level II Ecoregion {na_l2_code} ({na_l2_name}) "
            f"and Level I Ecoregion {na_l1_code} ({na_l1_name})."
        ),
        "schema:identifier": property_value(
            "https://www.epa.gov/eco-research/ecoregions",
            "US Level III Ecoregion Code",
            l3_code,
        ),
        "schema:additionalProperty": [
            property_value(
                "https://www.cec.org/north-american-environmental-atlas/terrestrial-ecoregions-level-iii/",
                "North American Level III Ecoregion Code",
                na_l3_code,
            ),
            property_value(
                "https://www.cec.org/north-american-environmental-atlas/terrestrial-ecoregions-level-ii/",
                "North American Level II Ecoregion",
                f"{na_l2_code} {na_l2_name}",
            ),
            property_value(
                "https://www.cec.org/north-american-environmental-atlas/terrestrial-ecoregions-level-i/",
                "North American Level I Ecoregion",
                f"{na_l1_code} {na_l1_name}",
            ),
        ],
        "rdfs:seeAlso": {"@id": EPA_ECOREGIONS_URL},
        "gsp:hasGeometry": {
            "@type": f"http://www.opengis.net/ont/sf#{geometry.geom_type}",
            "gsp:asWKT": {
                "@type": "http://www.opengis.net/ont/geosparql#wktLiteral",
                "@value": wkt(geometry),
            },
        },
    }


def download(url: str, destination: Path, attempts: int = 3) -> None:
    for attempt in range(1, attempts + 1):
        try:
            LOGGER.info(f"Downloading {url} (attempt {attempt}/{attempts})")
            with urllib.request.urlopen(url) as response, open(destination, "wb") as f:
                shutil.copyfileobj(response, f, length=1024 * 1024)
            return
        except OSError as e:
            if attempt == attempts:
                raise
            LOGGER.warning(f"Download failed: {e}; retrying")
            time.sleep(5 * attempt)


@contextmanager
def local_gpkg(location: str) -> Iterator[Path]:
    """Yield a local path to the gpkg, downloading it to a temp dir if it is remote"""
    if Path(location).exists():
        yield Path(location)
        return
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "us_eco_l3.gpkg"
        download(location, path)
        yield path


def iter_rows(gpkg: Path) -> Iterator[dict]:
    with sqlite3.connect(f"{gpkg.resolve().as_uri()}?mode=ro", uri=True) as conn:
        # Guard against a future release silently switching back to a projected CRS
        (srs_id,) = conn.execute(
            "SELECT srs_id FROM gpkg_geometry_columns WHERE table_name = ?", (TABLE,)
        ).fetchone()
        if srs_id != EXPECTED_SRS_ID:
            raise ValueError(f"Expected EPSG:{EXPECTED_SRS_ID} geometry, got {srs_id}")

        cursor = conn.execute(
            f'SELECT * FROM "{TABLE}" ORDER BY CAST(US_L3CODE AS INTEGER)'
        )
        columns = [c[0].lower() for c in cursor.description]
        for values in cursor:
            yield dict(zip(columns, values))


def main(location: str) -> None:
    written = 0
    with local_gpkg(location) as gpkg:
        for row in iter_rows(gpkg):
            sys.stdout.write(json.dumps(row_to_jsonld(row), allow_nan=False))
            sys.stdout.write("\n")
            written += 1
    sys.stdout.flush()
    LOGGER.info(f"Wrote {written} features")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--gpkg",
        default=DEFAULT_GPKG,
        help="Path or URL of the us_eco_l3 GeoPackage",
    )
    args = parser.parse_args()
    main(args.gpkg)
