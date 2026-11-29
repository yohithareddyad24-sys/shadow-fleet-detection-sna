import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from analysis.ais_ingestion import load_raw_ais


class TestRawAisIngestion(unittest.TestCase):
    def test_scans_xlsx_sheets_and_normalizes_heading_as_course(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "vessels.xlsx"
            with pd.ExcelWriter(path) as writer:
                pd.DataFrame([{
                    "MMSI": "123456789",
                    "SHIPNAME": "ALPHA",
                    "IMO": "9123456",
                    "LAT": 36.1,
                    "LON": 14.2,
                    "SOG": 8.5,
                    "Heading": 91,
                    "Flag": "Malta",
                    "VesselType": "Tanker",
                    "Timestamp": "2026-01-01T00:00:00Z",
                }]).to_excel(writer, sheet_name="AIS", index=False)
                pd.DataFrame([{"site_code": "AA1"}]).to_excel(
                    writer, sheet_name="metadata", index=False
                )

            vessels, _, loaded_files = load_raw_ais(Path(temp_dir))

            self.assertEqual(len(vessels), 1)
            self.assertEqual(vessels.iloc[0]["vessel_name"], "ALPHA")
            self.assertEqual(vessels.iloc[0]["vessel_type"], "Tanker")
            self.assertEqual(vessels.iloc[0]["cog"], 91)
            self.assertEqual(vessels.iloc[0]["heading"], 91)
            self.assertEqual(loaded_files, [str(path)])

    def test_scans_nested_csv_and_json_and_builds_proximity_edges(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            raw_dir = Path(temp_dir)
            nested = raw_dir / "ais"
            nested.mkdir()
            (nested / "tracks.csv").write_text(
                "MMSI,Latitude,LON,SOG,COG,BaseDateTime,VesselName,IMO,Flag\n"
                "123456789,36.1,14.2,0.5,90,2026-01-01T00:00:00Z,ALPHA,9123456,Malta\n"
                "234567890,36.1,14.2,1.0,95,2026-01-01T00:00:00Z,BETA,9234567,Panama\n"
                "123456789,36.2,14.3,8.0,100,2026-01-01T09:00:00Z,ALPHA,9123456,Malta\n",
                encoding="utf-8",
            )
            (nested / "static.json").write_text(
                json.dumps([{
                    "sourceMMSI": "345678901",
                    "shipName": "GAMMA",
                    "imoNumber": "9345678",
                    "shipType": "Tanker",
                }]),
                encoding="utf-8",
            )
            pd.DataFrame([{
                "MMSI": "678901234",
                "LAT": 52.1,
                "LON": 4.3,
                "Timestamp": "2026-01-02T00:00:00Z",
                "VesselName": "DELTA",
                "Flag": "Netherlands",
            }]).to_parquet(nested / "tracks.parquet")
            (raw_dir / "not_ais.csv").write_text(
                "sitecode,sitename\nAA1,Protected area\n",
                encoding="utf-8",
            )

            vessels, interactions, loaded_files = load_raw_ais(raw_dir)

            by_mmsi = vessels.set_index("mmsi")
            self.assertEqual(
                set(by_mmsi.index),
                {"123456789", "234567890", "345678901", "678901234"},
            )
            self.assertEqual(by_mmsi.loc["123456789", "vessel_name"], "ALPHA")
            self.assertEqual(by_mmsi.loc["123456789", "lat"], 36.2)
            self.assertGreaterEqual(by_mmsi.loc["123456789", "ais_gap_count"], 1)
            self.assertEqual(by_mmsi.loc["345678901", "imo"], "9345678")
            self.assertEqual(len(interactions), 1)
            self.assertEqual(len(loaded_files), 3)


if __name__ == "__main__":
    unittest.main()
