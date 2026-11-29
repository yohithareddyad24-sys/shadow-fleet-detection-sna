import pandas as pd
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class TestUnifiedApiData(unittest.TestCase):
    def test_probability_tier_boundaries(self):
        self.assertEqual(server._tier_for_probability(0.75), "RED")
        self.assertEqual(server._tier_for_probability(0.74), "YELLOW")
        self.assertEqual(server._tier_for_probability(0.45), "YELLOW")
        self.assertEqual(server._tier_for_probability(0.449), "GREEN")
        self.assertEqual(server._tier_for_probability(0.2, "Port Support / Pilot"), "BLUE")

    def test_raw_pipeline_runs_isolation_forest_random_forest_and_sna(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "tracks.csv"
            rows = []
            for index in range(10):
                rows.append({
                    "MMSI": str(300000000 + index),
                    "Latitude": 36.1 + index * 0.001,
                    "Longitude": 14.2,
                    "SOG": 0.4 if index == 0 else 8.0,
                    "COG": 90,
                    "BaseDateTime": f"2026-01-01T00:0{index}:00Z",
                    "VesselName": f"VESSEL_{index}",
                })
            rows.append({
                "MMSI": "300000000",
                "Latitude": 36.2,
                "Longitude": 14.2,
                "SOG": 8.0,
                "COG": 100,
                "BaseDateTime": "2026-01-01T09:00:00Z",
                "VesselName": "VESSEL_0",
            })
            pd.DataFrame(rows).to_csv(path, index=False)
            server._pipeline_cache.update({"signature": None, "data": None, "source_files": []})

            with patch.object(server, "_raw_directory", return_value=Path(temp_dir)):
                vessels, interactions, graph, sna, risk = server.get_pipeline_data()

            self.assertEqual(len(vessels), 10)
            self.assertTrue(graph.is_directed())
            self.assertEqual(len(sna), 10)
            self.assertIn("ml_risk_probability", risk.columns)
            self.assertTrue(risk["ml_risk_probability"].between(0, 1).all())

    def test_api_payloads_expose_four_tier_vessel_and_graph_fields(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            server._pipeline_cache.update({"signature": None, "data": None, "source_files": []})
            with patch.object(server, "_raw_directory", return_value=Path(temp_dir)):
                vessels = server.list_vessels(limit=5)
                self.assertEqual(len(vessels), 5)
                vessel = vessels[0]
                self.assertIn(vessel["tier"], {"RED", "YELLOW", "GREEN", "BLUE"})
                for field in (
                    "id", "imo", "prob", "coords", "sog", "cog", "anomaly",
                    "type", "cluster", "station", "inDeg", "outDeg", "bet",
                    "zone", "inDanger", "connected",
                    "historical_timeline",
                ):
                    self.assertIn(field, vessel)
                self.assertEqual(vessel["id"], f"AIS-{vessel['mmsi']}")
                self.assertEqual(vessel["prob"], vessel["probability"])
                self.assertEqual(vessel["coords"], [vessel["lng"], vessel["lat"]])

                graph = server.get_network_graph(limit=5)
                self.assertIn("elements", graph)
                self.assertTrue(any(
                    element["data"].get("type") == "port"
                    for element in graph["elements"]
                ))

                aco_paths = server.list_aco_paths(limit=5)
                self.assertIn("aco_result", aco_paths)
                self.assertTrue(all("pheromone_score" in path for path in aco_paths["paths"]))

                analytics = server.get_metrics_summary()
                self.assertEqual(
                    analytics["total_vessels"],
                    sum(item["count"] for item in analytics["tier_distribution"]),
                )


if __name__ == "__main__":
    unittest.main()
