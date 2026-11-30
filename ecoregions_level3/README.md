# ecoregions_level3 bulk runner

Geoconnex bulk JSON-LD export of [EPA Level III ecoregions](https://www.epa.gov/eco-research/level-iii-and-iv-ecoregions-continental-united-states),
templated directly from the [ref_ecoregions](https://github.com/internetofwater/ref_ecoregions) GeoPackage release. See `AGENTS.md` for design notes.

```sh
make deps    # install dependencies
make test    # run tests
make run     # download the gpkg and template it to stdout as NDJSON
```
