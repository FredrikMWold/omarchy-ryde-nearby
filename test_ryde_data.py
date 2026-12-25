import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import owntracks
import ryde_data


class LocationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        state = patch.object(owntracks, "STATE_DIR", self.base)
        state.start()
        self.addCleanup(state.stop)
        self.location_path = self.base / "state/location.json"
        self.cache_path = self.base / "cache/data.json"
        for name, value in (
            ("LOCATION_PATH", self.location_path),
            ("CACHE_PATH", self.cache_path),
        ):
            replacement = patch.object(ryde_data, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        environment = patch.dict(
            ryde_data.os.environ, {"XDG_RUNTIME_DIR": str(self.base / "runtime")}
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.position = ryde_data.manual_location(59.91, 10.75, "Oslo")

    def run_main(self, *args):
        output = io.StringIO()
        with patch.object(ryde_data.sys, "argv", ["ryde_data.py", *args]):
            with contextlib.redirect_stdout(output):
                code = ryde_data.main()
        return code, json.loads(output.getvalue())

    def test_missing_saved_position_is_not_a_default(self):
        self.assertIsNone(ryde_data.saved_location())

    def test_last_phone_fix_survives_silence_and_manual_override(self):
        report = {"_type": "location", "lat": 59.9, "lon": 10.7, "acc": 8, "tst": 1000}
        with patch.object(owntracks.time, "time", return_value=1010) as clock, \
                patch.object(ryde_data, "build_data", side_effect=lambda loc: {"location": loc}):
            owntracks.accept(report)
            clock.return_value = 90000
            owntracks.accept({**report, "tst": 990, "lat": 40})
            phone = self.run_main()[1]["location"]
            self.assertEqual(phone["source"], "OwnTracks")
            self.assertEqual(phone["lat"], report["lat"])
            self.assertEqual(self.run_main("--set-location", "59.91", "10.75", "Oslo")[1]["location"], self.position)
            owntracks.accept({**report, "tst": 90000})
            self.assertEqual(self.run_main()[1]["location"], self.position)
            self.assertEqual(self.run_main("--automatic")[1]["location"]["tst"], 90000)

    def test_unusable_phone_reports_are_ignored(self):
        report = {"_type": "location", "lat": 59.9, "lon": 10.7, "acc": 8, "tst": 1000}
        with patch.object(owntracks.time, "time", return_value=1000):
            for change in ({"lat": True}, {"lon": 181}, {"acc": 1001}, {"acc": 0},
                           {"tst": 0}, {"tst": 1100}, {"_type": "transition"}):
                self.assertIsNone(owntracks.location({**report, **change}))

    def test_manual_position_survives_reload(self):
        ryde_data.save_location(self.position)
        self.assertEqual(ryde_data.saved_location(), self.position)

    def test_invalid_coordinates_are_rejected(self):
        for lat, lon in ((91, 0), (0, 181), (float("nan"), 0), (0, float("inf"))):
            with self.subTest(lat=lat, lon=lon):
                with self.assertRaisesRegex(RuntimeError, "valid position"):
                    ryde_data.manual_location(lat, lon, "Invalid")

    def test_corrupt_saved_position_is_reported(self):
        self.location_path.parent.mkdir(parents=True)
        self.location_path.write_text("not json")
        with self.assertRaisesRegex(RuntimeError, "Could not read"):
            ryde_data.saved_location()

    def test_unavailable_position_never_fetches_or_caches_default_data(self):
        with patch.object(ryde_data, "build_data") as build:
            code, payload = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("Location unknown", payload["error"])
        self.assertEqual(payload["errorCode"], "location_unavailable")
        self.assertIsNone(payload["location"])
        self.assertFalse(self.cache_path.exists())
        build.assert_not_called()

    def test_manual_selection_is_persisted(self):
        data = {"location": self.position, "vehicles": []}
        with patch.object(
            ryde_data, "build_data", return_value=data
        ) as build:
            code, payload = self.run_main("--set-location", "59.91", "10.75", "Oslo")
        self.assertEqual(code, 0)
        self.assertEqual(payload, data)
        self.assertEqual(json.loads(self.cache_path.read_text()), data)
        self.assertEqual(ryde_data.saved_location(), self.position)
        build.assert_called_once_with(self.position)

    def test_refresh_uses_manual_position(self):
        ryde_data.save_location(self.position)
        with patch.object(
            ryde_data, "build_data", return_value={"location": self.position}
        ) as build:
            code, _ = self.run_main()
        self.assertEqual(code, 0)
        build.assert_called_once_with(self.position)

    def test_clearing_override_keeps_phone_position(self):
        ryde_data.save_location(self.position)
        automatic = {**self.position, "isManual": False, "accuracy": 50}
        with patch.object(
            owntracks, "latest", return_value=automatic
        ) as precise, patch.object(
            ryde_data, "build_data", return_value={"location": automatic}
        ) as build:
            code, _ = self.run_main("--automatic")
        self.assertEqual(code, 0)
        self.assertFalse(self.location_path.exists())
        precise.assert_called_once_with()
        build.assert_called_once_with(automatic)

    def test_failed_automatic_does_not_restore_manual_position(self):
        ryde_data.save_location(self.position)
        with patch.object(ryde_data, "build_data") as build:
            code, payload = self.run_main("--automatic")
        self.assertEqual(code, 1)
        self.assertIsNone(payload["location"])
        self.assertFalse(self.location_path.exists())
        build.assert_not_called()

    def test_feed_failure_keeps_selected_position_and_reports_error(self):
        self.cache_path.parent.mkdir(parents=True)
        self.cache_path.write_text('{"location": "old position"}')
        with patch.object(
            ryde_data, "build_data", side_effect=RuntimeError("Entur unavailable")
        ):
            code, payload = self.run_main("--set-location", "59.91", "10.75", "Oslo")
        self.assertEqual(code, 1)
        self.assertEqual(payload["error"], "Entur unavailable")
        self.assertEqual(payload["location"], self.position)
        self.assertEqual(ryde_data.saved_location(), self.position)
        self.assertFalse(self.cache_path.exists())

    def test_lost_automatic_location_removes_cached_position(self):
        self.cache_path.parent.mkdir(parents=True)
        self.cache_path.write_text('{"location": "old position"}')
        code, payload = self.run_main()
        self.assertEqual(code, 1)
        self.assertIsNone(payload["location"])
        self.assertFalse(self.cache_path.exists())

    def test_outside_service_area_is_explicit_and_retains_position(self):
        with patch.object(
            owntracks, "latest", return_value=self.position
        ), patch.object(
            ryde_data, "build_data",
            side_effect=RuntimeError("No scooter service area is near Oslo"),
        ):
            code, payload = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(payload["errorCode"], "outside_service_area")
        self.assertEqual(payload["location"], self.position)

    def test_invalid_selection_does_not_overwrite_saved_position(self):
        ryde_data.save_location(self.position)
        for lat in ("nan", "91", "not-a-number"):
            with self.subTest(lat=lat):
                code, payload = self.run_main("--set-location", lat, "10.75", "Bad")
                self.assertEqual(code, 1)
                self.assertIn("valid position", payload["error"])
                self.assertEqual(ryde_data.saved_location(), self.position)


class SearchTests(unittest.TestCase):
    def test_search_encodes_query_and_converts_geojson_coordinates(self):
        response = {
            "features": [{
                "geometry": {"coordinates": [10.753, 59.910]},
                "properties": {"label": "Oslo S, Oslo"},
            }]
        }
        with patch.object(ryde_data, "fetch_json", return_value=response) as fetch:
            result = ryde_data.search_locations("  Oslo & station  ")
        query = parse_qs(urlparse(fetch.call_args.args[0]).query)
        self.assertEqual(query["text"], ["Oslo & station"])
        self.assertEqual(query["size"], ["5"])
        self.assertEqual(result["results"][0]["lat"], 59.910)
        self.assertEqual(result["results"][0]["lon"], 10.753)
        self.assertTrue(result["results"][0]["isManual"])

    def test_empty_search_does_not_send_request(self):
        with patch.object(ryde_data, "fetch_json") as fetch:
            with self.assertRaisesRegex(RuntimeError, "Enter a place"):
                ryde_data.search_locations("  ")
        fetch.assert_not_called()

    def test_empty_results_are_distinct_from_network_failure(self):
        with patch.object(ryde_data, "fetch_json", return_value={"features": []}):
            self.assertEqual(ryde_data.search_locations("Unknown"), {"results": []})
        with patch.object(
            ryde_data, "fetch_json", side_effect=RuntimeError("Could not reach Entur")
        ):
            with self.assertRaisesRegex(RuntimeError, "Could not reach Entur"):
                ryde_data.search_locations("Oslo")

    def test_invalid_search_payload_is_reported(self):
        for response in (
            None, [], {}, {"features": {}}, {"features": [None]},
            {"features": [{"geometry": None, "properties": {}}]},
            {"features": [{"geometry": {"coordinates": None}, "properties": {}}]},
        ):
            with self.subTest(response=response):
                with patch.object(ryde_data, "fetch_json", return_value=response):
                    with self.assertRaisesRegex(RuntimeError, "invalid search"):
                        ryde_data.search_locations("Oslo")

    def test_search_command_never_resolves_or_saves_a_position(self):
        output = io.StringIO()
        with patch.object(
            ryde_data.sys, "argv", ["ryde_data.py", "--search", "Oslo"]
        ), patch.object(
            ryde_data, "search_locations", return_value={"results": []}
        ), patch.object(
            owntracks, "latest"
        ) as precise, patch.object(
            ryde_data, "save_location"
        ) as save, contextlib.redirect_stdout(output):
            code = ryde_data.main()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue()), {"results": []})
        precise.assert_not_called()
        save.assert_not_called()

    def test_request_timeout_becomes_an_explicit_error(self):
        with patch.object(ryde_data, "urlopen", side_effect=TimeoutError("Timed out")):
            with self.assertRaisesRegex(RuntimeError, "Could not reach Entur"):
                ryde_data.search_locations("Oslo")


class DistanceTests(unittest.TestCase):
    def test_manual_position_is_used_for_service_area_and_distance(self):
        position = ryde_data.manual_location(59.91, 10.75, "Selected position")
        types = {
            "data": {
                "vehicle_types": [{
                    "vehicle_type_id": "scooter",
                    "form_factor": "scooter_standing",
                    "max_range_meters": 56300,
                }]
            }
        }
        status = {
            "data": {
                "vehicles": [
                    {
                        "vehicle_id": "nearby",
                        "vehicle_type_id": "scooter",
                        "lat": 59.911,
                        "lon": 10.75,
                        "current_range_meters": 28150,
                    },
                    {
                        "vehicle_id": "far-away",
                        "vehicle_type_id": "scooter",
                        "lat": 59.95,
                        "lon": 10.75,
                    },
                ]
            }
        }
        def fetch_feed(url):
            if url.endswith("/vehicle_types"):
                return types
            if "/voioslo/" in url:
                nearby = status["data"]["vehicles"][0]
                return {"data": {"vehicles": [
                    {**nearby, "lat": 59.9105, "current_fuel_percent": 0.83},
                    {**nearby, "is_reserved": True},
                    {**nearby, "is_disabled": True},
                ]}}
            return status

        with patch.object(ryde_data, "fetch_json", side_effect=fetch_feed) as fetch:
            data = ryde_data.build_data(position)
        self.assertEqual({call.args[0].split("/")[-2] for call in fetch.call_args_list},
                         {"rydeoslo", "voioslo"})
        self.assertEqual(data["count"], 2)
        self.assertAlmostEqual(data["nearestDistanceKm"], 0.0556, places=4)
        self.assertEqual([(v["provider"], v["batteryPercent"]) for v in data["vehicles"]],
                         [("Voi", 83), ("Ryde", 50)])
        self.assertEqual(data["terrain"]["confidence"], "unavailable")
        self.assertEqual(data["location"], position)

    def test_empty_voi_fleet_is_not_a_feed_failure(self):
        feeds = [{"data": {"vehicle_types": []}}, {"data": {"vehicles": []}}]
        with patch.object(ryde_data, "fetch_json", side_effect=feeds):
            self.assertEqual(ryde_data.fetch_scooters("voistavanger", "Voi", 59, 6), [])

    def test_missing_types_or_unclassified_fleet_still_fails(self):
        for types, vehicles in [({}, []), ({"vehicle_types": []}, [{"vehicle_type_id": "a"}])]:
            feeds = [{"data": types}, {"data": {"vehicles": vehicles}}]
            with patch.object(ryde_data, "fetch_json", side_effect=feeds):
                with self.assertRaisesRegex(RuntimeError, "Invalid Voi"):
                    ryde_data.fetch_scooters("voistavanger", "Voi", 59, 6)

    def test_one_feed_failure_keeps_other_scooters(self):
        def fetch(system_id, provider, lat, lon):
            if provider == "Ryde":
                raise RuntimeError("Offline")
            return [{"provider": provider, "distanceKm": 0.1}]

        with patch.object(ryde_data, "fetch_scooters", side_effect=fetch):
            data = ryde_data.build_data(ryde_data.manual_location(58.97, 5.73, "Stavanger"))
        self.assertEqual(data["unavailable"], ["Ryde"])
        self.assertEqual(data["vehicles"][0]["provider"], "Voi")

    def test_all_feeds_down_is_not_an_empty_map(self):
        with patch.object(ryde_data, "fetch_scooters", side_effect=RuntimeError("Offline")):
            with self.assertRaisesRegex(RuntimeError, "Entur"):
                ryde_data.build_data(ryde_data.manual_location(58.97, 5.73, "Stavanger"))


if __name__ == "__main__":
    unittest.main()
