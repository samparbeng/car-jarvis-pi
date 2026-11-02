#!/bin/bash
# Builds the offline navigation data for Car Jarvis: routing tiles, the place
# search database and the map, for the regions below. Runs in Docker on the PC:
#   docker run --rm -v "$PWD/nav:/nav:ro" -v "$PWD/work/nav-data:/out" debian:trixie bash /nav/build-nav-data.sh
# Output goes to /out; install-nav-data.ps1 copies it to the Pi.
set -euo pipefail

REGIONS="${NAV_REGIONS:-north-america/us/pennsylvania north-america/us/new-jersey}"
BBOX="${NAV_BBOX:--80.6,38.9,-73.85,42.35}"   # west,south,east,north
PYVALHALLA_VERSION=3.9.1
PMTILES_VERSION=1.31.2
BASEMAPS_ASSETS=https://github.com/protomaps/basemaps-assets/archive/refs/heads/main.tar.gz

export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get -qq install -y --no-install-recommends python3 python3-venv osmium-tool curl ca-certificates tar >/dev/null

W=/tmp/nav; mkdir -p "$W"; cd "$W"
python3 -m venv venv
export PATH="$W/venv/bin:$PATH"
venv/bin/pip -q install "pyvalhalla==$PYVALHALLA_VERSION"
ls venv/bin | grep -i valhalla

echo "== Road data"
PBFS=""
for r in $REGIONS; do
    f="$(basename "$r").osm.pbf"
    curl -fsSL -o "$f" "https://download.geofabrik.de/$r-latest.osm.pbf"
    PBFS="$PBFS $f"
done
# shellcheck disable=SC2086
osmium merge -O -o region.osm.pbf $PBFS
osmium fileinfo -g header.option.osmosis_replication_timestamp region.osm.pbf > osm-date.txt || true

echo "== Routing tiles"
mkdir -p valhalla_tiles
venv/bin/valhalla_build_config --mjolnir-tile-dir "$W/valhalla_tiles" --mjolnir-tile-extract "$W/valhalla_tiles.tar" \
    --mjolnir-traffic-extract "" --mjolnir-timezone "" --mjolnir-admin "" > valhalla.json
venv/bin/valhalla_build_tiles -c valhalla.json region.osm.pbf
venv/bin/valhalla_build_extract -c valhalla.json -v --overwrite

echo "== Place search"
osmium tags-filter -O -o places.osm.pbf region.osm.pbf \
    nwr/place nwr/amenity nwr/shop nwr/tourism nwr/leisure nwr/office nwr/healthcare nwr/historic nwr/aeroway=aerodrome \
    nwr/railway=station nwr/public_transport=station "nwr/addr:housenumber" w/highway
osmium export -O -f geojsonseq -o places.geojsonseq places.osm.pbf
venv/bin/python -I /nav/build_places.py places.geojsonseq places.db

echo "== Map"
curl -fsSL "https://github.com/protomaps/go-pmtiles/releases/download/v$PMTILES_VERSION/go-pmtiles_${PMTILES_VERSION}_Linux_x86_64.tar.gz" | tar xz pmtiles
for back in 1 2 3 4 5 6 7 8 9 10; do
    day=$(date -u -d "$back days ago" +%Y%m%d)
    if curl -fsI "https://build.protomaps.com/$day.pmtiles" >/dev/null; then break; fi
done
./pmtiles extract "https://build.protomaps.com/$day.pmtiles" map.pmtiles --bbox="$BBOX" --maxzoom=15
echo "map build: $day"

echo "== Map fonts and icons"
mkdir -p assets; curl -fsSL "$BASEMAPS_ASSETS" | tar xz --strip-components=1 -C assets
rm -rf assets/.git* assets/README* assets/*.md

echo "== Packing"
rm -rf /out/*
mv valhalla_tiles.tar places.db map.pmtiles /out/
tar cf /out/assets.tar -C assets .
{ echo "regions: $REGIONS"; echo "bbox: $BBOX"; echo "pyvalhalla: $PYVALHALLA_VERSION"; echo "map: $day"; echo "osm: $(cat osm-date.txt)"; } > /out/manifest.txt
(cd /out && sha256sum valhalla_tiles.tar places.db map.pmtiles assets.tar > SHA256SUMS)
ls -lh /out; cat /out/manifest.txt
