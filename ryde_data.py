#!/usr/bin/env python3

import argparse
import fcntl
import gzip
import json
import math
import os
import statistics
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import owntracks

ENTUR_BASE = "https://api.entur.io/mobility/v2/gbfs/v3"
GEOCODER_URL = "https://api.entur.io/geocoder/v1/search"
ENTUR_HEADERS = {
    "ET-Client-Name": "fredrik-omarchy-ryde-nearby",
    "User-Agent": "fredrik-omarchy-ryde-nearby/1.1",
}
SYSTEMS = (
    ("Ålesund", 62.4722, 6.1495, "rydeaalesund"),
    ("Arendal", 58.4618, 8.7724, "voiarendal"),
    ("Bærum", 59.8909, 10.5278, "rydebaerum", "voibaerum"),
    ("Fredrikstad", 59.2181, 10.9298, "rydefredrikstad", "voifredrikstad"),
    ("Kristiansand", 58.1467, 7.9956, "voikristiansand"),
    ("Lillestrøm", 59.9560, 11.0492, "rydelillestrom", "voilillestrom"),
    ("Moss", 59.4340, 10.6577, "voimoss"),
    ("Oslo", 59.9139, 10.7522, "rydeoslo", "voioslo"),
    ("Porsgrunn", 59.1405, 9.6561, "rydeporsgrunn"),
    ("Sandefjord", 59.1313, 10.2166, "rydesandefjord"),
    ("Sarpsborg", 59.2841, 11.1096, "rydesarpsborg"),
    ("Skien", 59.2096, 9.6090, "rydeskien"),
    ("Stavanger", 58.9700, 5.7331, "rydestavanger", "voistavanger"),
    ("Tønsberg", 59.2675, 10.4076, "rydetonsberg"),
    ("Tromsø", 69.6492, 18.9553, "rydetromso"),
    ("Trondheim", 63.4305, 10.3951, "rydetrondheim", "voitrondheim"),
)
RADIUS_KM = 1.5
CACHE_PATH = (
    Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    / "fredrik.ryde-nearby"
    / "data.json"
)
TERRAIN_CACHE_PATH = CACHE_PATH.parent / "terrain"
LOCATION_PATH = (
    Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    / "fredrik.ryde-nearby"
    / "location.json"
)
TERRAIN_BASE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"
TERRAIN_VALID_SIZES = {
    1201 * 1201 * 2,
    3601 * 3601 * 2,
}
TERRAIN_MAX_BYTES = max(TERRAIN_VALID_SIZES)
TERRAIN_SAMPLE_RADIUS_M = 30
TERRAIN_MAX_SPREAD_M = 10
TERRAIN_ALLOWANCE_M = 5
UPHILL_EFFORT_FACTOR = 5000 / 600


class LocationUnavailable(RuntimeError):
    pass


def manual_location(lat, lon, label):
    if not (
        math.isfinite(lat) and math.isfinite(lon)
        and -90 <= lat <= 90 and -180 <= lon <= 180
    ):
        raise RuntimeError("Choose a valid position on the map")
    return {
        "lat": lat,
        "lon": lon,
        "accuracy": 0,
        "source": "Manual location",
        "label": label.strip() or "Selected position",
        "isManual": True,
    }


def saved_location():
    try:
        payload = json.loads(LOCATION_PATH.read_text())
        return manual_location(
            float(payload["lat"]), float(payload["lon"]), payload["label"]
        )
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise RuntimeError(f"Could not read the saved position: {error}") from error


def save_location(location):
    try:
        LOCATION_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = LOCATION_PATH.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(location) + "\n")
        temporary_path.replace(LOCATION_PATH)
    except OSError as error:
        raise RuntimeError(f"Could not save the selected position: {error}") from error


def search_locations(query):
    if not query.strip():
        raise RuntimeError("Enter a place or address to search")
    payload = fetch_json(
        GEOCODER_URL + "?" + urlencode({"text": query.strip(), "size": 5, "lang": "en"})
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
        raise RuntimeError("Entur returned invalid search results")
    results = []
    for feature in payload["features"]:
        if (
            not isinstance(feature, dict)
            or not isinstance(feature.get("geometry"), dict)
            or not isinstance(feature.get("properties"), dict)
        ):
            raise RuntimeError("Entur returned invalid search results")
        coordinates = feature.get("geometry", {}).get("coordinates", [])
        label = feature.get("properties", {}).get("label")
        if not (
            isinstance(coordinates, list) and len(coordinates) >= 2
            and isinstance(label, str)
            and all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in coordinates[:2]
            )
        ):
            raise RuntimeError("Entur returned invalid search results")
        results.append(manual_location(coordinates[1], coordinates[0], label))
    return {"results": results}


def haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371.0088
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lon = math.radians(lon2 - lon1)
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lon / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(value))


def fetch_json(url):
    request = Request(url, headers=ENTUR_HEADERS)
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"Entur returned HTTP {error.code}") from error
    except URLError as error:
        raise RuntimeError(f"Could not reach Entur: {error.reason}") from error
    except OSError as error:
        raise RuntimeError(f"Could not reach Entur: {error}") from error
    except json.JSONDecodeError as error:
        raise RuntimeError("Entur returned invalid data") from error


def terrain_tile_name(lat, lon):
    south = math.floor(lat)
    west = math.floor(lon)
    latitude = f"{'N' if south >= 0 else 'S'}{abs(south):02d}"
    longitude = f"{'E' if west >= 0 else 'W'}{abs(west):03d}"
    return latitude + longitude, south, west


def ensure_terrain_tile(name):
    TERRAIN_CACHE_PATH.mkdir(parents=True, exist_ok=True)
    path = TERRAIN_CACHE_PATH / f"{name}.hgt"
    if path.exists() and path.stat().st_size in TERRAIN_VALID_SIZES:
        return path
    if path.exists():
        path.unlink()

    temporary_path = path.with_suffix(".tmp")
    url = f"{TERRAIN_BASE_URL}/{name[:3]}/{name}.hgt.gz"
    request = Request(
        url,
        headers={"User-Agent": ENTUR_HEADERS["User-Agent"]},
    )
    try:
        with urlopen(request, timeout=20) as response:
            with gzip.GzipFile(fileobj=response) as compressed:
                with temporary_path.open("wb") as output:
                    written = 0
                    while True:
                        chunk = compressed.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > TERRAIN_MAX_BYTES:
                            raise RuntimeError("Terrain tile exceeded the expected size")
                        output.write(chunk)
        if temporary_path.stat().st_size not in TERRAIN_VALID_SIZES:
            raise RuntimeError("Terrain tile had an unexpected size")
        temporary_path.replace(path)
        return path
    except (HTTPError, URLError, OSError, EOFError, gzip.BadGzipFile) as error:
        temporary_path.unlink(missing_ok=True)
        raise RuntimeError(f"Local terrain data unavailable: {error}") from error
    except RuntimeError:
        temporary_path.unlink(missing_ok=True)
        raise


class TerrainGrid:
    def __init__(self, path, south, west):
        self.data = path.read_bytes()
        self.side = math.isqrt(len(self.data) // 2)
        if self.side * self.side * 2 != len(self.data):
            raise RuntimeError("Terrain tile grid was invalid")
        self.south = south
        self.west = west

    def elevation(self, lat, lon):
        row = (self.south + 1 - lat) * (self.side - 1)
        column = (lon - self.west) * (self.side - 1)
        row = max(0, min(self.side - 1, row))
        column = max(0, min(self.side - 1, column))
        row0 = math.floor(row)
        column0 = math.floor(column)
        row1 = min(self.side - 1, row0 + 1)
        column1 = min(self.side - 1, column0 + 1)
        row_fraction = row - row0
        column_fraction = column - column0
        samples = (
            (row0, column0, (1 - row_fraction) * (1 - column_fraction)),
            (row0, column1, (1 - row_fraction) * column_fraction),
            (row1, column0, row_fraction * (1 - column_fraction)),
            (row1, column1, row_fraction * column_fraction),
        )
        weighted = []
        for sample_row, sample_column, weight in samples:
            value = struct.unpack_from(
                ">h",
                self.data,
                2 * (sample_row * self.side + sample_column),
            )[0]
            if value != -32768 and weight > 0:
                weighted.append((value, weight))
        if not weighted:
            return None
        total_weight = sum(weight for _, weight in weighted)
        return sum(value * weight for value, weight in weighted) / total_weight


class TerrainSampler:
    def __init__(self):
        self.grids = {}
        self.errors = {}

    def elevation(self, lat, lon):
        name, south, west = terrain_tile_name(lat, lon)
        if name not in self.grids and name not in self.errors:
            try:
                self.grids[name] = TerrainGrid(
                    ensure_terrain_tile(name),
                    south,
                    west,
                )
            except RuntimeError as error:
                self.errors[name] = str(error)
        grid = self.grids.get(name)
        return grid.elevation(lat, lon) if grid else None


def offset_coordinate(lat, lon, north_meters, east_meters):
    latitude = lat + north_meters / 111320
    longitude_scale = 111320 * math.cos(math.radians(lat))
    longitude = lon + east_meters / longitude_scale
    return latitude, longitude


def percentile(values, fraction):
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def elevation_profile(sampler, lat, lon, radius_meters):
    coordinates = [(lat, lon)]
    for index in range(8):
        angle = 2 * math.pi * index / 8
        coordinates.append(
            offset_coordinate(
                lat,
                lon,
                radius_meters * math.cos(angle),
                radius_meters * math.sin(angle),
            )
        )
    values = [
        elevation
        for sample_lat, sample_lon in coordinates
        if (elevation := sampler.elevation(sample_lat, sample_lon)) is not None
    ]
    if len(values) < 7:
        return None
    return {
        "median": statistics.median(values),
        "spread": percentile(values, 0.9) - percentile(values, 0.1),
        "samples": len(values),
    }


def add_elevation_data(location, vehicles):
    for vehicle in vehicles:
        vehicle.update(
            {
                "elevationM": None,
                "endpointGainM": None,
                "effectiveUphillM": None,
                "uphillAdjustedDistanceKm": vehicle["distanceKm"],
            }
        )

    sampler = TerrainSampler()
    accuracy = float(location.get("accuracy") or 0)
    usable_location = (
        not location.get("isFallback")
        and 0 < accuracy <= 100
    )
    location_profile = (
        elevation_profile(sampler, location["lat"], location["lon"], accuracy)
        if usable_location
        else None
    )
    if location_profile:
        location["elevationM"] = round(location_profile["median"])
        location["elevationSampleSpreadM"] = round(location_profile["spread"], 1)

    location_confident = (
        location_profile is not None
        and location_profile["spread"] <= TERRAIN_MAX_SPREAD_M
    )
    adjusted_count = 0
    if location_confident:
        for vehicle in vehicles:
            vehicle_profile = elevation_profile(
                sampler,
                vehicle["lat"],
                vehicle["lon"],
                TERRAIN_SAMPLE_RADIUS_M,
            )
            if (
                vehicle_profile is None
                or vehicle_profile["spread"] > TERRAIN_MAX_SPREAD_M
            ):
                continue
            endpoint_gain = max(
                0,
                vehicle_profile["median"] - location_profile["median"],
            )
            effective_uphill = max(0, endpoint_gain - TERRAIN_ALLOWANCE_M)
            effort_meters = (
                vehicle["distanceKm"] * 1000
                + effective_uphill * UPHILL_EFFORT_FACTOR
            )
            vehicle.update(
                {
                    "elevationM": round(vehicle_profile["median"]),
                    "elevationSampleSpreadM": round(
                        vehicle_profile["spread"], 1
                    ),
                    "endpointGainM": round(endpoint_gain),
                    "effectiveUphillM": round(effective_uphill),
                    "uphillAdjustedDistanceKm": round(effort_meters / 1000, 4),
                }
            )
            adjusted_count += 1

    return {
        "available": bool(sampler.grids),
        "confidence": "usable" if location_confident else "unavailable",
        "source": "SRTM1 local terrain",
        "resolutionM": 30,
        "method": "endpoint-only",
        "allowanceM": TERRAIN_ALLOWANCE_M,
        "effortFactor": round(UPHILL_EFFORT_FACTOR, 2),
        "adjustedVehicles": adjusted_count,
        "errors": list(sampler.errors.values()),
    }


def fetch_scooters(system_id, provider, lat, lon):
    types_payload = fetch_json(f"{ENTUR_BASE}/{system_id}/vehicle_types")
    types = types_payload.get("data", {}).get("vehicle_types")
    if not isinstance(types, list):
        raise RuntimeError(f"Invalid {provider} scooter feed")
    scooter_types = {
        vehicle_type["vehicle_type_id"]: vehicle_type.get("max_range_meters")
        for vehicle_type in types
        if vehicle_type.get("form_factor") == "scooter_standing"
    }
    status_payload = fetch_json(f"{ENTUR_BASE}/{system_id}/vehicle_status")

    vehicles = []
    entries = status_payload.get("data", {}).get("vehicles")
    if not isinstance(entries, list) or (entries and not scooter_types):
        raise RuntimeError(f"Invalid {provider} scooter feed")
    for vehicle in entries:
        if vehicle.get("vehicle_type_id") not in scooter_types:
            continue
        if vehicle.get("is_reserved") or vehicle.get("is_disabled"):
            continue
        vehicle_lat = vehicle.get("lat")
        vehicle_lon = vehicle.get("lon")
        if not (isinstance(vehicle_lat, (int, float)) and -90 <= vehicle_lat <= 90
                and isinstance(vehicle_lon, (int, float)) and -180 <= vehicle_lon <= 180):
            continue
        distance = haversine_km(lat, lon, vehicle_lat, vehicle_lon)
        if distance > RADIUS_KM:
            continue
        current_range = vehicle.get("current_range_meters")
        maximum_range = scooter_types.get(vehicle.get("vehicle_type_id"))
        charge = vehicle.get("current_fuel_percent")
        battery = None
        if isinstance(charge, (int, float)) and 0 <= charge <= 1:
            battery = round(charge * 100)
        elif (isinstance(current_range, (int, float))
              and isinstance(maximum_range, (int, float)) and maximum_range > 0):
            battery = max(0, min(100, round(current_range / maximum_range * 100)))
        vehicles.append(
            {
                "provider": provider,
                "vehicleId": vehicle.get("vehicle_id"),
                "lat": vehicle_lat,
                "lon": vehicle_lon,
                "distanceKm": round(distance, 4),
                "rangeKm": (
                    round(current_range / 1000, 1)
                    if isinstance(current_range, (int, float))
                    else None
                ),
                "batteryPercent": battery,
            }
        )

    return vehicles


def build_data(location):
    lat, lon = location["lat"], location["lon"]
    city = min(SYSTEMS, key=lambda item: haversine_km(lat, lon, item[1], item[2]))
    system_name, city_lat, city_lon, *systems = city
    if haversine_km(lat, lon, city_lat, city_lon) > 80:
        raise RuntimeError(f"No scooter service area is near {location['label']}")

    vehicles = []
    unavailable = []
    with ThreadPoolExecutor(max_workers=len(systems)) as pool:
        feeds = {}
        for system_id in systems:
            provider = "Voi" if system_id.startswith("voi") else "Ryde"
            feeds[provider] = pool.submit(fetch_scooters, system_id, provider, lat, lon)
        for provider, result in feeds.items():
            try:
                vehicles.extend(result.result())
            except (RuntimeError, AttributeError, TypeError, KeyError, ValueError):
                unavailable.append(provider)
                if len(unavailable) == len(feeds):
                    raise RuntimeError("Could not load scooter data from Entur")

    vehicles.sort(key=lambda item: item["distanceKm"])
    terrain = add_elevation_data(location, vehicles)
    return {
        "location": location,
        "systemName": system_name,
        "radiusKm": RADIUS_KM,
        "count": len(vehicles),
        "nearestDistanceKm": vehicles[0]["distanceKm"] if vehicles else None,
        "nearestProximityDistanceKm": (
            vehicles[0]["uphillAdjustedDistanceKm"] if vehicles else None
        ),
        "terrain": terrain,
        "unavailable": unavailable,
        "vehicles": vehicles,
        "fetchedAt": int(time.time()),
    }


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--search", metavar="QUERY")
    actions.add_argument("--set-location", nargs=3, metavar=("LAT", "LON", "LABEL"))
    actions.add_argument("--automatic", action="store_true")
    args = parser.parse_args()
    if args.search is not None:
        try:
            print(json.dumps(search_locations(args.search)))
            return 0
        except RuntimeError as error:
            print(json.dumps({"error": str(error), "errorCode": "search_failed"}))
            return 1

    runtime_dir = Path(
        os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    )
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with (runtime_dir / "fredrik.ryde-nearby.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        location = None
        try:
            if args.automatic:
                LOCATION_PATH.unlink(missing_ok=True)
                CACHE_PATH.unlink(missing_ok=True)
            if args.set_location:
                try:
                    lat, lon = map(float, args.set_location[:2])
                except ValueError as error:
                    raise RuntimeError("Choose a valid position on the map") from error
                save_location(manual_location(lat, lon, args.set_location[2]))
                CACHE_PATH.unlink(missing_ok=True)
            location = saved_location() or owntracks.latest()
            if location is None:
                raise LocationUnavailable("Location unknown. Search for a place to set your position.")
            encoded = json.dumps(
                build_data(location),
                ensure_ascii=True,
                separators=(",", ":"),
            )
            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = CACHE_PATH.with_suffix(".tmp")
            temporary_path.write_text(encoded + "\n")
            temporary_path.replace(CACHE_PATH)
            print(encoded)
        except (RuntimeError, OSError) as error:
            if isinstance(error, LocationUnavailable):
                try:
                    CACHE_PATH.unlink(missing_ok=True)
                except OSError as cache_error:
                    print(f"Could not clear the old position cache: {cache_error}", file=sys.stderr)
            message = str(error)
            code = (
                "location_unavailable"
                if isinstance(error, LocationUnavailable)
                else "outside_service_area"
                if message.startswith("No scooter service area")
                else "fetch_failed"
            )
            print(json.dumps({"error": message, "errorCode": code, "location": location}))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
