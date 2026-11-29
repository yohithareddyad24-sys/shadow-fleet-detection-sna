"""Chunked ingestion and normalization for raw AIS datasets."""

from __future__ import annotations

from itertools import combinations
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple
import logging
import re
import json

import numpy as np
import pandas as pd


LOGGER = logging.getLogger(__name__)
CHUNK_SIZE = 100_000
MAX_INTERACTION_EDGES = 100_000

ALIASES = {
    "mmsi": {"mmsi", "sourcemmsi", "source_mmsi", "vesselmmsi", "shipmmsi"},
    "lat": {"lat", "latitude"},
    "lon": {"lon", "lng", "long", "longitude"},
    "sog": {"sog", "speed", "speedoverground"},
    "cog": {"cog", "course", "courseoverground", "heading", "trueheading"},
    "heading": {"heading", "trueheading"},
    "timestamp": {"timestamp", "basedatetime", "datetime", "time", "t", "ts", "receivertimestamp", "messagetimestamp"},
    "vessel_name": {"vesselname", "name", "shipname"},
    "imo": {"imo", "imonumber"},
    "flag": {"flag", "flagstate", "flagcountry", "country"},
    "vessel_type": {"vesseltype", "shiptype", "typeofmobile", "type"},
    "destination": {"destination", "eta"},
    "draught": {"draught", "draft"},
    "navigational_status": {"navigationalstatus", "status"},
}
SUPPORTED_RAW_SUFFIXES = {".csv", ".json", ".parquet", ".xlsx"}

BASE_COLUMNS = [
    "mmsi", "vessel_name", "imo", "flag", "vessel_type", "lat", "lon",
    "sog", "cog", "heading", "timestamp", "destination", "draught",
    "ais_gap_count", "spoofing_incident_count", "flag_risk_weight",
    "track_count", "first_seen", "last_seen", "weekly_track_counts",
]


def _column_map(columns: Iterable[str]) -> Dict[str, str]:
    tokens = {re.sub(r"[^a-z0-9]", "", str(column).lower()): str(column) for column in columns}
    result: Dict[str, str] = {}
    for canonical, aliases in ALIASES.items():
        for alias in aliases:
            if alias in tokens:
                result[canonical] = tokens[alias]
                break
    return result


def _iter_file_frames(path: Path) -> Iterator[pd.DataFrame]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        yield from pd.read_csv(path, dtype=str, chunksize=CHUNK_SIZE, low_memory=False)
    elif suffix == ".json":
        with path.open("r", encoding="utf-8-sig") as source:
            first_character = next((character for character in source.read(4096) if not character.isspace()), "")
        if first_character == "[":
            yield pd.read_json(path)
        else:
            chunks = None
            try:
                chunks = iter(pd.read_json(path, lines=True, chunksize=CHUNK_SIZE))
                first_chunk = next(chunks)
                if "mmsi" in _column_map(first_chunk.columns):
                    yield first_chunk
                    yield from chunks
                    return
            except (ValueError, StopIteration):
                pass
            if chunks is not None:
                with path.open("r", encoding="utf-8-sig") as source:
                    payload = json.load(source)
            else:
                with path.open("r", encoding="utf-8-sig") as source:
                    payload = json.load(source)

            def find_records(value):
                if isinstance(value, list):
                    if value and isinstance(value[0], dict) and "mmsi" in _column_map(value[0].keys()):
                        return value
                    for child in value:
                        result = find_records(child)
                        if result is not None:
                            return result
                elif isinstance(value, dict):
                    if "mmsi" in _column_map(value.keys()):
                        return [value]
                    for child in value.values():
                        result = find_records(child)
                        if result is not None:
                            return result
                return None

            records = find_records(payload)
            if records is not None:
                yield pd.DataFrame(records)
    elif suffix == ".parquet":
        try:
            import pyarrow.parquet as parquet
        except ImportError:
            yield pd.read_parquet(path)
            return
        parquet_file = parquet.ParquetFile(path)
        for batch in parquet_file.iter_batches(batch_size=CHUNK_SIZE):
            yield batch.to_pandas()
    elif suffix == ".xlsx":
        with pd.ExcelFile(path) as workbook:
            for sheet_name in workbook.sheet_names:
                yield pd.read_excel(workbook, sheet_name=sheet_name, dtype=str)


def _normalized_frame(frame: pd.DataFrame) -> pd.DataFrame:
    columns = _column_map(frame.columns)
    if "mmsi" not in columns:
        return pd.DataFrame()

    normalized = pd.DataFrame(index=frame.index)
    for canonical, source in columns.items():
        normalized[canonical] = frame[source]
    if "cog" not in normalized and "heading" in normalized:
        normalized["cog"] = normalized["heading"]
    if "heading" not in normalized and "cog" in normalized:
        normalized["heading"] = normalized["cog"]

    normalized["mmsi"] = (
        normalized["mmsi"].astype("string").str.strip().str.replace(r"\.0$", "", regex=True)
    )
    normalized = normalized[
        normalized["mmsi"].notna()
        & normalized["mmsi"].ne("")
        & normalized["mmsi"].str.lower().ne("nan")
        & normalized["mmsi"].str.lower().ne("none")
    ]
    if normalized.empty:
        return normalized

    for column in ("lat", "lon", "sog", "cog", "heading", "draught"):
        if column in normalized:
            normalized[column] = pd.to_numeric(normalized[column], errors="coerce")

    if "timestamp" in normalized:
        raw_times = normalized["timestamp"]
        numeric_times = pd.to_numeric(raw_times, errors="coerce")
        numeric_mask = numeric_times.notna()
        parsed = pd.to_datetime(raw_times, errors="coerce", utc=True)
        if numeric_mask.any():
            median = numeric_times[numeric_mask].abs().median()
            unit = "ms" if median >= 1e11 else "s"
            parsed.loc[numeric_mask] = pd.to_datetime(
                numeric_times[numeric_mask], unit=unit, errors="coerce", utc=True
            )
        normalized["timestamp"] = parsed
    else:
        normalized["timestamp"] = pd.NaT

    for column in ("vessel_name", "imo", "flag", "vessel_type", "destination", "navigational_status"):
        if column not in normalized:
            normalized[column] = pd.NA
        else:
            normalized[column] = normalized[column].astype("string").str.strip().replace("", pd.NA)

    return normalized.reset_index(drop=True)


def load_raw_ais(raw_dir: Path) -> Tuple[pd.DataFrame, pd.DataFrame, List[str]]:
    """Scan supported files recursively and return normalized vessels and encounter edges."""
    raw_dir = Path(raw_dir)
    if not raw_dir.exists():
        return pd.DataFrame(columns=BASE_COLUMNS), pd.DataFrame(), []

    files = sorted(
        path for path in raw_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_RAW_SUFFIXES
    )
    vessels: Dict[str, dict] = {}
    last_seen: Dict[str, pd.Timestamp] = {}
    edge_counts: Dict[Tuple[str, str], int] = {}
    loaded_files: List[str] = []

    for path in files:
        loaded_from_file = False
        try:
            if path.suffix.lower() == ".csv":
                if "mmsi" not in _column_map(pd.read_csv(path, nrows=0).columns):
                    LOGGER.info("Skipping AIS file without a recognized MMSI column: %s", path)
                    continue
            elif path.suffix.lower() == ".xlsx":
                with pd.ExcelFile(path) as workbook:
                    has_mmsi = any(
                        "mmsi" in _column_map(
                            pd.read_excel(workbook, sheet_name=sheet_name, nrows=0).columns
                        )
                        for sheet_name in workbook.sheet_names
                    )
                if not has_mmsi:
                    LOGGER.info("Skipping AIS workbook without a recognized MMSI column: %s", path)
                    continue
            elif path.suffix.lower() == ".parquet":
                import pyarrow.parquet as parquet
                if "mmsi" not in _column_map(parquet.ParquetFile(path).schema.names):
                    LOGGER.info("Skipping AIS file without a recognized MMSI column: %s", path)
                    continue

            for source_frame in _iter_file_frames(path):
                frame = _normalized_frame(source_frame)
                if frame.empty:
                    continue
                loaded_from_file = True
                frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce", utc=True)
                frame.sort_values(["mmsi", "timestamp"], inplace=True, na_position="first")

                if "timestamp" in frame and frame["timestamp"].notna().any():
                    gaps = frame.groupby("mmsi", sort=False)["timestamp"].diff()
                    frame["_gap"] = (gaps > pd.Timedelta(hours=6)).astype(int)
                else:
                    frame["_gap"] = 0

                grouped = frame.groupby("mmsi", sort=False)
                latest = grouped.tail(1).set_index("mmsi")
                counts = grouped.size()
                gap_counts = grouped["_gap"].sum()
                first_times = grouped["timestamp"].min()
                last_times = grouped["timestamp"].max()
                timed_rows = frame.loc[frame["timestamp"].notna(), ["mmsi", "timestamp"]].copy()
                timed_rows["_week"] = timed_rows["timestamp"].dt.strftime("%Y-%m-%d")
                weekly_counts = {
                    key: dict(zip(values.index.get_level_values(1), values.to_numpy()))
                    for key, values in timed_rows.groupby(["mmsi", "_week"], sort=False).size().groupby(level=0)
                }

                for mmsi, row in latest.iterrows():
                    key = str(mmsi)
                    first_time = first_times.get(mmsi, pd.NaT)
                    last_time = last_times.get(mmsi, pd.NaT)
                    prior_time = last_seen.get(key)
                    boundary_gap = int(
                        prior_time is not None
                        and pd.notna(first_time)
                        and first_time > prior_time
                        and first_time - prior_time > pd.Timedelta(hours=6)
                    )

                    record = vessels.setdefault(key, {
                        "mmsi": key,
                        "vessel_name": "UNKNOWN_VESSEL",
                        "imo": "",
                        "flag": "Unknown",
                        "vessel_type": "Unknown",
                        "lat": np.nan,
                        "lon": np.nan,
                        "sog": 0.0,
                        "cog": 0.0,
                        "heading": 0.0,
                        "timestamp": pd.NaT,
                        "destination": "",
                        "draught": np.nan,
                        "ais_gap_count": 0,
                        "spoofing_incident_count": 0,
                        "flag_risk_weight": 0.0,
                        "track_count": 0,
                        "first_seen": pd.NaT,
                        "last_seen": pd.NaT,
                        "weekly_track_counts": {},
                    })

                    for column in ("vessel_name", "imo", "flag", "vessel_type", "destination", "draught"):
                        value = row.get(column)
                        if pd.notna(value) and str(value).strip():
                            record[column] = value

                    if pd.notna(last_time) and (
                        pd.isna(record["timestamp"]) or last_time >= record["timestamp"]
                    ):
                        for column in ("lat", "lon", "sog", "cog", "heading", "timestamp"):
                            value = row.get(column)
                            if pd.notna(value):
                                record[column] = value

                    record["track_count"] += int(counts.get(mmsi, 0))
                    record["ais_gap_count"] += int(gap_counts.get(mmsi, 0)) + boundary_gap
                    if pd.notna(first_time) and (
                        pd.isna(record["first_seen"]) or first_time < record["first_seen"]
                    ):
                        record["first_seen"] = first_time
                    if pd.notna(last_time) and (
                        pd.isna(record["last_seen"]) or last_time > record["last_seen"]
                    ):
                        record["last_seen"] = last_time
                    for week_key, week_count in weekly_counts.get(mmsi, {}).items():
                        record["weekly_track_counts"][str(week_key)] = (
                            record["weekly_track_counts"].get(str(week_key), 0) + int(week_count)
                        )
                    if pd.notna(last_time) and (prior_time is None or last_time > prior_time):
                        last_seen[key] = last_time

                if {"lat", "lon", "timestamp"}.issubset(frame.columns):
                    encounters = frame[
                        frame["lat"].between(-90, 90)
                        & frame["lon"].between(-180, 180)
                        & frame["timestamp"].notna()
                    ].copy()
                    if not encounters.empty:
                        encounters["_time_bin"] = encounters["timestamp"].dt.floor("1h")
                        encounters["_lat_bin"] = (encounters["lat"] * 10).round().astype(int)
                        encounters["_lon_bin"] = (encounters["lon"] * 10).round().astype(int)
                        encounter_keys = ["_time_bin", "_lat_bin", "_lon_bin"]
                        shared_cells = encounters.groupby(encounter_keys, sort=False)["mmsi"].transform(
                            "nunique"
                        ).gt(1)
                        for _, group in encounters.loc[shared_cells].groupby(encounter_keys, sort=False):
                            ids = (
                                group.sort_values(["timestamp", "mmsi"])
                                .drop_duplicates("mmsi")["mmsi"]
                                .astype(str)
                                .tolist()
                            )
                            if len(ids) < 2:
                                continue
                            if len(ids) > 12:
                                ids = ids[:12]
                            for source, target in combinations(ids, 2):
                                edge = (source, target)
                                if edge in edge_counts:
                                    edge_counts[edge] += 1
                                elif len(edge_counts) < MAX_INTERACTION_EDGES:
                                    edge_counts[edge] = 1
            if loaded_from_file:
                loaded_files.append(str(path))
            else:
                LOGGER.info("Skipping AIS file without a recognized MMSI column: %s", path)
        except Exception:
            LOGGER.exception("Failed to read raw AIS file %s", path)

    vessel_frame = pd.DataFrame(vessels.values(), columns=BASE_COLUMNS)
    if not vessel_frame.empty:
        vessel_frame["mmsi"] = vessel_frame["mmsi"].astype(str)
        vessel_frame["vessel_type"] = vessel_frame["vessel_type"].replace(
            {"": "Unknown", "nan": "Unknown", "None": "Unknown"}
        )
        vessel_frame["ais_gap_count"] = vessel_frame["ais_gap_count"].fillna(0).astype(int)
        vessel_frame["spoofing_incident_count"] = 0
        vessel_frame["flag_risk_weight"] = 0.0
        vessel_frame["track_count"] = vessel_frame["track_count"].fillna(0).astype(int)

    interactions = pd.DataFrame(
        [
            {
                "source_mmsi": source,
                "target_mmsi": target,
                "interaction_type": "AIS_PROXIMITY_SEQUENCE",
                "interaction_count": count,
                "avg_duration_hours": 1.0,
                "interaction_risk": 0.65,
                "avg_distance_nm": 1.0,
            }
            for (source, target), count in edge_counts.items()
        ],
        columns=[
            "source_mmsi", "target_mmsi", "interaction_type",
            "interaction_count", "avg_duration_hours", "interaction_risk",
            "avg_distance_nm",
        ],
    )
    return vessel_frame, interactions, loaded_files
