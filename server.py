"""
FastAPI Backend Server for Shadow Fleet AI Platform.
Wraps Member 3's Social Network Analysis (SNA) and Ant Colony Optimization (ACO) modules.
"""

from pathlib import Path
import sys
import logging
import os
import threading
from typing import Dict, Any, List, Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import networkx as nx
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest, RandomForestClassifier

# Add current dir to path
current_dir = Path(__file__).resolve().parent
if str(current_dir) not in sys.path:
    sys.path.insert(0, str(current_dir))

from analysis.graph_builder import (
    load_vessel_data,
    load_interaction_data,
    build_vessel_graph,
    get_graph_summary,
)
from analysis.sna_metrics import (
    compute_sna_metrics,
    extract_connected_components,
    get_top_influential_vessels,
)
from analysis.risk_scoring import compute_composite_risk_scores
from analysis.aco_optimizer import AntColonyPathOptimizer
from analysis.ais_ingestion import SUPPORTED_RAW_SUFFIXES, load_raw_ais

LOGGER = logging.getLogger(__name__)

app = FastAPI(
    title="Shadow Fleet AI — Maritime Intelligence API",
    description="SNA & ACO Maritime Risk Assessment Engine",
    version="1.0.0",
)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Geographic anchors for synthetic demonstration positions
VESSEL_GEO_ANCHORS = {
    "999000001": {"lat": 36.42, "lng": 22.85, "port": "Laconic Gulf (Offshore)", "heading": 142, "speed": 1.2, "status": "LOITERING"},
    "999000002": {"lat": 36.48, "lng": 22.91, "port": "Laconic Gulf STS Area", "heading": 138, "speed": 0.8, "status": "STS_OPERATION"},
    "999000003": {"lat": 1.28, "lng": 103.85, "port": "Singapore Anchorage", "heading": 85, "speed": 11.4, "status": "UNDERWAY"},
    "999000004": {"lat": 35.89, "lng": 14.51, "port": "Malta Hurd's Bank", "heading": 210, "speed": 0.5, "status": "STS_OPERATION"},
    "999000005": {"lat": 57.72, "lng": 11.96, "port": "Skagerrak Approaches", "heading": 315, "speed": 3.4, "status": "ANOMALOUS_DRIFT"},
    "999000006": {"lat": 35.95, "lng": 14.62, "port": "Malta Offshore Transfer Zone", "heading": 195, "speed": 0.6, "status": "STS_OPERATION"},
    "999000007": {"lat": 1.34, "lng": 104.12, "port": "Eastern Singapore Strait", "heading": 72, "speed": 8.5, "status": "UNDERWAY"},
    "999000008": {"lat": 36.12, "lng": -5.35, "port": "Strait of Gibraltar (Eastern Anchor)", "heading": 260, "speed": 2.1, "status": "LOITERING"},
    "999000009": {"lat": 36.38, "lng": 22.79, "port": "Laconic Gulf Support Area", "heading": 140, "speed": 4.5, "status": "ESCORT_SUPPORT"},
    "999000010": {"lat": 36.05, "lng": -5.28, "port": "Algeciras Approaches", "heading": 275, "speed": 9.8, "status": "UNDERWAY"},
    "999000011": {"lat": -17.73, "lng": 168.32, "port": "Port Vila Offshore", "heading": 45, "speed": 3.0, "status": "FISHING_OPERATION"},
    "999000012": {"lat": 17.49, "lng": -88.19, "port": "Belize City Roadstead", "heading": 110, "speed": 0.0, "status": "ANCHORED"},
}

VESSEL_DETAILS_EXTRA = {
    "999000001": {
        "imo": "9248102",
        "dwt": 105400,
        "year_built": 2003,
        "registered_owner": "Alcyone Maritime Ltd (Marshall Islands SPV)",
        "commercial_operator": "Pontus Ocean Shipmanagement (Dubai)",
        "beneficial_owner": "Undisclosed Holding Entity (UAE)",
        "draught_m": 14.8,
        "destination": "UNKNOWN / FOR ORDERS",
        "eta": "2026-10-28 14:00 UTC",
    },
    "999000002": {
        "imo": "9312564",
        "dwt": 74999,
        "year_built": 2005,
        "registered_owner": "Silver Tides Shipping Corp (Liberia)",
        "commercial_operator": "Nautilus Marine Services (Istanbul)",
        "beneficial_owner": "Trans-Caspian Energy Holdings",
        "draught_m": 12.2,
        "destination": "HIGH SEAS STS",
        "eta": "2026-10-27 08:30 UTC",
    },
    "999000004": {
        "imo": "9194567",
        "dwt": 159200,
        "year_built": 2001,
        "registered_owner": "Aegean Zenith Co (Malta)",
        "commercial_operator": "Helios Marine Trading",
        "beneficial_owner": "Mediterranean Energy Traders S.A.",
        "draught_m": 16.5,
        "destination": "MALTA OFFSHORE",
        "eta": "2026-10-29 18:00 UTC",
    },
    "999000005": {
        "imo": "9283741",
        "dwt": 49990,
        "year_built": 2004,
        "registered_owner": "Nordic Wave Shipping Inc",
        "commercial_operator": "Aurora Ship Management",
        "beneficial_owner": "Eastern Baltic Logistics FZE",
        "draught_m": 11.4,
        "destination": "FOR ORDERS",
        "eta": "2026-10-30 06:00 UTC",
    },
    "999000006": {
        "imo": "9215890",
        "dwt": 298500,
        "year_built": 2002,
        "registered_owner": "Pacific Star Marine SA (Gabon)",
        "commercial_operator": "Oceanic Matrix Ltd (Hong Kong)",
        "beneficial_owner": "Horizon Golden Holdings",
        "draught_m": 20.8,
        "destination": "OFFSHORE STS TRANSFER",
        "eta": "2026-10-27 22:00 UTC",
    },
    "999000008": {
        "imo": "9299412",
        "dwt": 113000,
        "year_built": 2006,
        "registered_owner": "Pearl Maritime Ventures",
        "commercial_operator": "Atlas Bunkering & Logistics",
        "beneficial_owner": "Equator Navigation Inc",
        "draught_m": 14.1,
        "destination": "GIBRALTAR STRAIT",
        "eta": "2026-10-29 11:30 UTC",
    },
}

# In-memory database of investigation cases
investigation_cases = [
    {
        "id": "CASE-2026-0891",
        "title": "Laconic Gulf Multi-Tier STS Rendezvous Chain",
        "created_at": "2026-10-25 14:30 UTC",
        "status": "OPEN_INVESTIGATION",
        "priority": "HIGH",
        "analyst": "Operational Desk 03",
        "vessels": ["999000001", "999000002", "999000004", "999000006"],
        "notes": "Observed 18.5h proximity event between MOCK_NEPTUNE_FEEDER and MOCK_OCEAN_SHADOW with draft variance. Follow-up transfer chain identified leading towards Malta Hurd Bank.",
    },
    {
        "id": "CASE-2026-0892",
        "title": "Skagerrak Dark AIS Gap & Speed Anomaly",
        "created_at": "2026-10-26 09:15 UTC",
        "status": "IN_REVIEW",
        "priority": "MEDIUM",
        "analyst": "Operational Desk 01",
        "vessels": ["999000005"],
        "notes": "15 consecutive AIS transmission gaps totaling 72 hours unmonitored passage. Transponder reactivated with modified declared destination.",
    }
]
dispatched_alerts = []

# Models
class ACORequest(BaseModel):
    source: str
    destination: str
    num_ants: Optional[int] = 15
    num_iterations: Optional[int] = 25
    alpha: Optional[float] = 1.0
    beta: Optional[float] = 2.0
    evaporation_rate: Optional[float] = 0.2

class InvestigationCase(BaseModel):
    title: str
    priority: str = "MEDIUM"
    vessels: List[str]
    notes: str


class AlertRequest(BaseModel):
    mmsi: str
    message: Optional[str] = "Analyst requested review"


PORT_LOCATIONS = {
    "Rotterdam": (51.924, 4.477),
    "Singapore": (1.352, 103.819),
    "Algeciras": (36.14, -5.447),
    "Houston": (29.735, -95.019),
    "New York": (40.713, -74.006),
    "Lagos": (6.524, 3.379),
    "Fujairah": (25.128, 56.326),
    "Mumbai": (19.076, 72.877),
    "Shanghai": (31.23, 121.473),
    "Santos": (-23.96, -46.333),
}

GEOGRAPHIC_ZONES = [
    ("Unlimited Danger Zone #1 (Mid-Atlantic)", -39, 27, -23, 38, True),
    ("Unlimited Danger Zone #2 (Alboran Sea)", -6.2, 34.8, -2.5, 37.2, True),
    ("Unlimited Danger Zone #3 (Gulf of Guinea)", -19, 4, -9, 13, True),
    ("Unlimited Danger Zone #4 (Gulf of Oman)", 56, 19, 64, 26, True),
    ("Limited Zone (US East Coast EEZ)", -77, 35, -68, 43, False),
    ("Limited Zone (EU Western Med EEZ)", -1, 38, 6, 44, False),
    ("Limited Zone (North Sea EEZ)", 1, 50, 7, 55, False),
]


def _number(value, default=0.0):
    try:
        numeric = float(value)
        return numeric if np.isfinite(numeric) else default
    except (TypeError, ValueError):
        return default


def _text(value, default=""):
    if value is None or pd.isna(value) or not str(value).strip() or str(value).lower() == "nan":
        return default
    return str(value).strip()


def _tier_for_probability(probability, vessel_type=""):
    score = _number(probability)
    if score < 0.45 and any(
        term in str(vessel_type).lower() for term in ("pilot", "survey", "support", "aid", "aton")
    ):
        return "BLUE"
    if score >= 0.75:
        return "RED"
    if score >= 0.45:
        return "YELLOW"
    return "GREEN"


def _nearest_port(lat, lon):
    if not np.isfinite(_number(lat, np.nan)) or not np.isfinite(_number(lon, np.nan)):
        return "International Waters"
    return min(
        PORT_LOCATIONS,
        key=lambda name: (
            (PORT_LOCATIONS[name][0] - float(lat)) ** 2
            + (PORT_LOCATIONS[name][1] - float(lon)) ** 2
        ),
    )


def _zone_at(lat, lon):
    for name, west, south, east, north, is_danger in GEOGRAPHIC_ZONES:
        if west <= lon <= east and south <= lat <= north:
            return name, is_danger
    return "International Waters", False


def _vessel_payload(row, G, risk_df):
    mmsi = str(row["mmsi"])
    lat = _number(row.get("lat"), 30.0)
    lon = _number(row.get("lon"), 20.0)
    geo = VESSEL_GEO_ANCHORS.get(mmsi, {})
    lat = geo.get("lat", lat)
    lon = geo.get("lng", lon)
    score = _number(row.get("composite_risk_score"))
    zone, in_danger = _zone_at(lat, lon)
    vessel_type = _text(row.get("vessel_type"), "Unknown")
    tier = _tier_for_probability(score, vessel_type)

    neighbor_ids = list(G.neighbors(mmsi)) if G.has_node(mmsi) else []
    if _name_map_cache["risk_df_id"] != id(risk_df):
        _name_map_cache["risk_df_id"] = id(risk_df)
        _name_map_cache["names"] = dict(
            zip(risk_df["mmsi"].astype(str), risk_df["vessel_name"].astype(str))
        )
    names = _name_map_cache["names"]
    nearest_port = geo.get("port", _nearest_port(lat, lon))
    connected = [names.get(str(neighbor), str(neighbor)) for neighbor in neighbor_ids]
    if nearest_port and nearest_port != "International Waters":
        connected.append(nearest_port)
    in_degree = G.in_degree(mmsi) if G.is_directed() and G.has_node(mmsi) else len(neighbor_ids)
    out_degree = G.out_degree(mmsi) if G.is_directed() and G.has_node(mmsi) else len(neighbor_ids)

    timeline_counts = row.get("weekly_track_counts", {})
    if not isinstance(timeline_counts, dict):
        timeline_counts = {}
    historical_timeline = [
        {"week": week, "observations": count}
        for week, count in sorted(timeline_counts.items())[-8:]
    ]
    return {
        "id": f"AIS-{mmsi}",
        "mmsi": mmsi,
        "vessel_name": _text(row.get("vessel_name"), "UNKNOWN_VESSEL"),
        "name": _text(row.get("vessel_name"), "UNKNOWN_VESSEL"),
        "flag": _text(row.get("flag"), "Unknown"),
        "vessel_type": vessel_type or "Unknown",
        "type": vessel_type or "Unknown",
        "flag_risk_weight": _number(row.get("flag_risk_weight")),
        "ais_gap_count": int(_number(row.get("ais_gap_count"))),
        "spoofing_incident_count": int(_number(row.get("spoofing_incident_count"))),
        "degree_centrality": _number(row.get("degree_centrality")),
        "betweenness_centrality": _number(row.get("betweenness_centrality")),
        "composite_risk_score": score,
        "probability": round(score * 100, 1),
        "prob": round(score * 100, 1),
        "risk_tier": tier,
        "tier": tier,
        "primary_risk_driver": _text(row.get("primary_risk_driver"), "Baseline"),
        "anomaly": _text(row.get("primary_risk_driver"), "Baseline"),
        "cluster": {
            "RED": "Cluster A",
            "YELLOW": "Cluster B",
            "GREEN": "Cluster C",
            "BLUE": "Cluster D",
        }[tier],
        "station": geo.get("station", "Central Maritime Enforcement Station"),
        "lat": lat,
        "lng": lon,
        "lon": lon,
        "coords": [lon, lat],
        "heading": _number(geo.get("heading", row.get("heading"))),
        "speed": _number(geo.get("speed", row.get("sog"))),
        "sog": _number(row.get("sog")),
        "course": _number(row.get("cog")),
        "cog": _number(row.get("cog")),
        "status": geo.get("status", "UNDERWAY"),
        "imo": _text(row.get("imo"), f"9{mmsi[-6:]}"),
        "destination": _text(row.get("destination"), "HIGH SEAS"),
        "draught_m": _number(row.get("draught")),
        "port": nearest_port,
        "zone": zone,
        "inDanger": in_danger,
        "inDeg": int(in_degree),
        "outDeg": int(out_degree),
        "bet": _number(row.get("betweenness_centrality")),
        "connected": connected,
        "neighbors": [
            {"target_mmsi": str(neighbor), "target_name": names.get(str(neighbor), str(neighbor))}
            for neighbor in neighbor_ids
        ],
        "track_count": int(_number(row.get("track_count"))),
        "first_seen": str(row.get("first_seen") or ""),
        "last_seen": str(row.get("last_seen") or row.get("timestamp") or ""),
        "historical_timeline": historical_timeline,
        "weekly_track_counts": timeline_counts,
    }


def _raw_directory() -> Path:
    configured = os.environ.get("SHADOW_FLEET_RAW_DIR")
    candidates = [
        Path(configured) if configured else None,
        current_dir / "raw",
        current_dir / "data" / "raw",
        current_dir.parent / "shadow-fleet-detection-sna" / "data" / "raw",
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_dir():
            return candidate
    return current_dir / "raw"


_pipeline_lock = threading.Lock()
_pipeline_cache = {"signature": None, "data": None, "source_files": []}
_name_map_cache = {"risk_df_id": None, "names": {}}


def _raw_signature(raw_dir: Path):
    return tuple(
        (str(path), path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(raw_dir.rglob("*"))
        if path.is_file() and path.suffix.lower() in SUPPORTED_RAW_SUFFIXES
    ) if raw_dir.exists() else ()


def _model_probability(vessels_df: pd.DataFrame) -> pd.Series:
    """Train an unsupervised anomaly detector and a pseudo-label RF triage model."""
    if len(vessels_df) < 4:
        return pd.Series(np.zeros(len(vessels_df)), index=vessels_df.index)

    features = pd.DataFrame({
        "speed": pd.to_numeric(vessels_df.get("sog"), errors="coerce"),
        "course": pd.to_numeric(vessels_df.get("cog"), errors="coerce"),
        "gaps": pd.to_numeric(vessels_df.get("ais_gap_count"), errors="coerce"),
        "tracks": pd.to_numeric(vessels_df.get("track_count"), errors="coerce"),
        "latitude": pd.to_numeric(vessels_df.get("lat"), errors="coerce"),
        "longitude": pd.to_numeric(vessels_df.get("lon"), errors="coerce"),
        "flag_risk": pd.to_numeric(vessels_df.get("flag_risk_weight"), errors="coerce"),
    }, index=vessels_df.index).replace([np.inf, -np.inf], np.nan).fillna(0.0)

    if len(features) < 8:
        return pd.Series(
            np.clip(
                features["gaps"].gt(0).astype(float) * 0.6
                + features["speed"].lt(1.0).astype(float) * 0.2
                + features["flag_risk"].clip(0, 1) * 0.2,
                0,
                1,
            ),
            index=vessels_df.index,
        )

    detector = IsolationForest(
        n_estimators=100,
        contamination="auto",
        random_state=42,
        n_jobs=-1,
    )
    labels = detector.fit_predict(features)
    anomaly_rank = pd.Series(-detector.decision_function(features), index=vessels_df.index).rank(pct=True)
    target = (labels < 0) | features["gaps"].gt(0) | (
        features["speed"].lt(1.0) & features["tracks"].gt(1)
    )
    if target.nunique() < 2:
        threshold = anomaly_rank.quantile(0.9)
        target = anomaly_rank >= threshold
    classifier = RandomForestClassifier(
        n_estimators=100,
        min_samples_leaf=2,
        class_weight="balanced",
        random_state=42,
        n_jobs=-1,
    )
    classifier.fit(features, target.astype(int))
    positive_class = list(classifier.classes_).index(1) if 1 in classifier.classes_ else None
    forest_probability = (
        classifier.predict_proba(features)[:, positive_class]
        if positive_class is not None
        else np.zeros(len(features))
    )
    return pd.Series(
        np.clip(0.8 * forest_probability + 0.2 * anomaly_rank.to_numpy(), 0, 1),
        index=vessels_df.index,
    )


def get_pipeline_data():
    raw_dir = _raw_directory()
    signature = _raw_signature(raw_dir)
    with _pipeline_lock:
        if _pipeline_cache["signature"] == signature and _pipeline_cache["data"] is not None:
            return _pipeline_cache["data"]

        vessels_df, interactions_df, source_files = load_raw_ais(raw_dir)
        if vessels_df.empty:
            data_dir = current_dir / "data"
            vessels_df = load_vessel_data(data_dir / "sample_vessels.csv")
            interactions_df = load_interaction_data(data_dir / "sample_interactions.csv")
            G = build_vessel_graph(vessels_df, interactions_df, directed=False)
            source_files = []
        else:
            interactions_df = load_interaction_data(interactions_df)
            G = build_vessel_graph(vessels_df, interactions_df, directed=True)

        sna_df = compute_sna_metrics(G)
        risk_df = compute_composite_risk_scores(sna_df)
        if not vessels_df.empty and "track_count" in vessels_df.columns:
            extra_columns = [
                column for column in (
                    "lat", "lon", "sog", "cog", "heading", "timestamp",
                    "imo", "destination", "draught", "track_count",
                    "first_seen", "last_seen", "weekly_track_counts",
                )
                if column in vessels_df.columns
            ]
            risk_df = risk_df.merge(
                vessels_df[["mmsi", *extra_columns]],
                on="mmsi",
                how="left",
                suffixes=("", "_ais"),
            )
            risk_df["ml_risk_probability"] = _model_probability(risk_df)
            risk_df["composite_risk_score"] = (
                0.65 * risk_df["ml_risk_probability"]
                + 0.2 * risk_df["betweenness_centrality"].clip(0, 1)
                + 0.15 * risk_df["degree_centrality"].clip(0, 1)
            ).clip(0, 1)
            risk_df["risk_tier"] = risk_df.apply(
                lambda row: _tier_for_probability(
                    row["composite_risk_score"], row["vessel_type"]
                ),
                axis=1,
            )
        elif not risk_df.empty:
            risk_df["risk_tier"] = risk_df.apply(
                lambda row: _tier_for_probability(
                    row["composite_risk_score"], row["vessel_type"]
                ),
                axis=1,
            )

        data = (vessels_df, interactions_df, G, sna_df, risk_df)
        _pipeline_cache.update({
            "signature": signature,
            "data": data,
            "source_files": source_files,
        })
        LOGGER.info("Loaded %s vessels from %s raw AIS files", len(vessels_df), len(source_files))
        return data

@app.get("/api/health")
def health_check():
    return {
        "status": "HEALTHY",
        "service": "Shadow Fleet AI Intelligence Server",
        "engine": "NetworkX + SNA + ACO",
        "disclaimer": "Synthetic demonstration environment for research and behavioral anomaly triage.",
    }

@app.get("/api/vessels")
def list_vessels(limit: Optional[int] = Query(default=None, ge=1, le=50000)):
    _, _, G, _, risk_df = get_pipeline_data()
    selected = risk_df if limit is None else risk_df.head(limit)
    return [_vessel_payload(row, G, risk_df) for _, row in selected.iterrows()]

@app.get("/api/vessels/{mmsi}")
def get_vessel(mmsi: str):
    _, _, G, sna_df, risk_df = get_pipeline_data()
    vessel_row = risk_df[risk_df["mmsi"] == mmsi]
    if vessel_row.empty:
        raise HTTPException(status_code=404, detail=f"Vessel MMSI {mmsi} not found.")
    
    row = vessel_row.iloc[0]
    geo = VESSEL_GEO_ANCHORS.get(mmsi, {"lat": 30.0, "lng": 20.0, "port": "International Waters", "heading": 0, "speed": 0, "status": "IDLE"})
    extra = VESSEL_DETAILS_EXTRA.get(mmsi, {
        "imo": f"9{mmsi[-6:]}",
        "dwt": 85000,
        "year_built": 2005,
        "registered_owner": "Independent Maritime Carrier",
        "commercial_operator": "Global Ocean Management",
        "beneficial_owner": "Private Shipping Group",
        "draught_m": 12.0,
        "destination": "MEDITERRANEAN SEA",
        "eta": "2026-10-29 12:00 UTC",
    })

    # Connected neighbors
    neighbors = []
    if G.has_node(mmsi):
        for n in G.neighbors(mmsi):
            edge_data = G.get_edge_data(mmsi, n)
            target_row = risk_df[risk_df["mmsi"] == n]
            target_name = target_row["vessel_name"].values[0] if not target_row.empty else n
            neighbors.append({
                "target_mmsi": n,
                "target_name": target_name,
                "interaction_type": edge_data.get("interaction_type", "RENDEZVOUS"),
                "interaction_count": edge_data.get("interaction_count", 1),
                "avg_duration_hours": edge_data.get("avg_duration_hours", 4.0),
                "interaction_risk": edge_data.get("interaction_risk", 0.5),
                "avg_distance_nm": edge_data.get("avg_distance_nm", 0.1),
            })

    # Historical trajectory points (synthetic illustrative trail)
    base_lat = geo["lat"]
    base_lng = geo["lng"]
    trajectory = [
        {"timestamp": "2026-10-24 06:00 UTC", "lat": base_lat - 0.9, "lng": base_lng - 1.2, "speed": 12.4, "course": 140, "event": "AIS_ACTIVE"},
        {"timestamp": "2026-10-24 18:00 UTC", "lat": base_lat - 0.6, "lng": base_lng - 0.8, "speed": 11.8, "course": 138, "event": "AIS_ACTIVE"},
        {"timestamp": "2026-10-25 04:00 UTC", "lat": base_lat - 0.3, "lng": base_lng - 0.4, "speed": 6.2, "course": 145, "event": "SPEED_REDUCTION"},
        {"timestamp": "2026-10-25 12:00 UTC", "lat": base_lat - 0.1, "lng": base_lng - 0.1, "speed": 1.1, "course": 142, "event": "STS_RENDEZVOUS_START"},
        {"timestamp": "2026-10-26 06:00 UTC", "lat": base_lat, "lng": base_lng, "speed": geo["speed"], "course": geo["heading"], "event": geo["status"]},
    ]

    # Dark AIS Gaps list
    gaps = []
    if int(row["ais_gap_count"]) > 0:
        gaps.append({
            "gap_id": f"GAP-{mmsi}-01",
            "start_time": "2026-10-24 22:15 UTC",
            "end_time": "2026-10-25 10:45 UTC",
            "duration_hours": 12.5,
            "last_known_pos": f"{base_lat - 0.4:.2f}N, {base_lng - 0.5:.2f}E",
            "reappearance_pos": f"{base_lat - 0.1:.2f}N, {base_lng - 0.1:.2f}E",
            "estimated_speed_discrepancy_knots": "+4.1 kn",
            "draught_delta_m": "+2.8 m (indicative of cargo loading)",
            "risk_assessment": "Transmission cessation in international waters adjacent to known STS anchorage",
        })
    if int(row["ais_gap_count"]) > 4:
        gaps.append({
            "gap_id": f"GAP-{mmsi}-02",
            "start_time": "2026-10-22 03:00 UTC",
            "end_time": "2026-10-22 17:30 UTC",
            "duration_hours": 14.5,
            "last_known_pos": f"{base_lat - 1.5:.2f}N, {base_lng - 1.9:.2f}E",
            "reappearance_pos": f"{base_lat - 1.0:.2f}N, {base_lng - 1.3:.2f}E",
            "estimated_speed_discrepancy_knots": "+1.8 kn",
            "draught_delta_m": "No significant change",
            "risk_assessment": "Unexplained AIS blackout during transit corridor passage",
        })

    return {
        "mmsi": mmsi,
        "vessel_name": row["vessel_name"],
        "flag": row["flag"],
        "vessel_type": row["vessel_type"],
        "flag_risk_weight": float(row["flag_risk_weight"]),
        "ais_gap_count": int(row["ais_gap_count"]),
        "spoofing_incident_count": int(row["spoofing_incident_count"]),
        "degree_centrality": float(row["degree_centrality"]),
        "betweenness_centrality": float(row["betweenness_centrality"]),
        "contrib_degree": float(row["contrib_degree"]),
        "contrib_betweenness": float(row["contrib_betweenness"]),
        "contrib_flag": float(row["contrib_flag"]),
        "contrib_ais_gaps": float(row["contrib_ais_gaps"]),
        "contrib_spoofing": float(row["contrib_spoofing"]),
        "composite_risk_score": float(row["composite_risk_score"]),
        "risk_tier": row["risk_tier"],
        "primary_risk_driver": row["primary_risk_driver"],
        "lat": geo["lat"],
        "lng": geo["lng"],
        "port": geo["port"],
        "heading": geo["heading"],
        "speed": geo["speed"],
        "status": geo["status"],
        "imo": extra["imo"],
        "dwt": extra["dwt"],
        "year_built": extra["year_built"],
        "registered_owner": extra["registered_owner"],
        "commercial_operator": extra["commercial_operator"],
        "beneficial_owner": extra["beneficial_owner"],
        "draught_m": extra["draught_m"],
        "destination": extra["destination"],
        "eta": extra["eta"],
        "neighbors": neighbors,
        "trajectory": trajectory,
        "ais_gaps": gaps,
        "disclaimer": "Analysis indicates anomalous behavioral patterns consistent with evasive operations. Requires human maritime intelligence verification.",
        **_vessel_payload(row, G, risk_df),
    }

@app.get("/api/network/graph")
@app.get("/api/sna/graph")
def get_network_graph(limit: int = Query(default=500, ge=1, le=5000)):
    _, interactions_df, G, sna_df, risk_df = get_pipeline_data()
    graph_vessels = risk_df.head(limit)
    graph_ids = set(graph_vessels["mmsi"].astype(str))
    graph = G.subgraph(graph_ids).copy()
    summary = get_graph_summary(graph)
    components = extract_connected_components(graph)
    
    risk_dict = dict(zip(risk_df["mmsi"], risk_df["composite_risk_score"]))
    name_dict = dict(zip(risk_df["mmsi"], risk_df["vessel_name"]))
    flag_dict = dict(zip(risk_df["mmsi"], risk_df["flag"]))
    tier_dict = dict(zip(risk_df["mmsi"], risk_df["risk_tier"]))
    betw_dict = dict(zip(risk_df["mmsi"], risk_df["betweenness_centrality"]))
    deg_dict = dict(zip(risk_df["mmsi"], risk_df["degree_centrality"]))
    
    # Cytoscape formatted elements
    elements = []
    
    # Nodes
    for node in graph.nodes():
        elements.append({
            "data": {
                "id": str(node),
                "label": name_dict.get(str(node), str(node)).replace("MOCK_", ""),
                "fullName": name_dict.get(str(node), str(node)),
                "flag": flag_dict.get(str(node), "Unknown"),
                "riskScore": risk_dict.get(str(node), 0.2),
                "riskTier": tier_dict.get(str(node), "BASELINE_LEGITIMATE"),
                "betweenness": betw_dict.get(str(node), 0.0),
                "degree": deg_dict.get(str(node), 0.0),
            }
        })
        
    # Edges
    for u, v, data in graph.edges(data=True):
        elements.append({
            "data": {
                "id": f"{u}-{v}",
                "source": str(u),
                "target": str(v),
                "interactionType": data.get("interaction_type", "RENDEZVOUS"),
                "count": data.get("interaction_count", 1),
                "duration": data.get("avg_duration_hours", 4.0),
                "risk": data.get("interaction_risk", 0.5),
                "distance": data.get("avg_distance_nm", 0.1),
            }
        })

    port_nodes = set()
    for _, row in graph_vessels.iterrows():
        payload = _vessel_payload(row, G, risk_df)
        port_name = payload["port"]
        if port_name == "International Waters":
            continue
        port_id = f"PORT:{port_name}"
        if port_id not in port_nodes:
            port_nodes.add(port_id)
            elements.append({
                "data": {
                    "id": port_id,
                    "label": port_name,
                    "type": "port",
                    "riskTier": "BLUE",
                }
            })
        elements.append({
            "data": {
                "id": f"{payload['mmsi']}-{port_id}",
                "source": payload["mmsi"],
                "target": port_id,
                "interactionType": "SHIP_TO_PORT",
                "count": 1,
                "risk": 0.0,
            }
        })
        
    return {
        "summary": summary,
        "components": components,
        "elements": elements,
        "vessels": [_vessel_payload(row, G, risk_df) for _, row in graph_vessels.iterrows()],
    }

@app.post("/api/optimizer/aco-path")
@app.post("/api/aco/paths")
def run_aco_path(req: ACORequest):
    _, _, G, _, risk_df = get_pipeline_data()
    
    if not G.has_node(req.source):
        raise HTTPException(status_code=400, detail=f"Source vessel {req.source} not in graph.")
    if not G.has_node(req.destination):
        raise HTTPException(status_code=400, detail=f"Destination vessel {req.destination} not in graph.")
        
    aco = AntColonyPathOptimizer(
        G,
        num_ants=req.num_ants or 15,
        num_iterations=req.num_iterations or 25,
        alpha=req.alpha or 1.0,
        beta=req.beta or 2.0,
        evaporation_rate=req.evaporation_rate or 0.2,
        seed=42,
    )
    result = aco.find_optimal_path(req.source, req.destination)
    
    # Add coordinates for hops so map can project the pathway
    hops_with_coords = []
    for mmsi in result.best_path:
        geo = VESSEL_GEO_ANCHORS.get(mmsi, {"lat": 35.0, "lng": 20.0, "port": "Sea", "heading": 0, "speed": 0, "status": "TRANSIT"})
        v_name = risk_df[risk_df["mmsi"] == mmsi]["vessel_name"].values[0] if not risk_df[risk_df["mmsi"] == mmsi].empty else mmsi
        hops_with_coords.append({
            "mmsi": mmsi,
            "vessel_name": v_name,
            "lat": geo["lat"],
            "lng": geo["lng"],
            "port": geo["port"],
        })
        
    res_dict = result.to_dict()
    res_dict["hops_with_coords"] = hops_with_coords
    res_dict["convergence_history"] = result.convergence_history
    return res_dict


@app.get("/api/aco/paths")
def list_aco_paths(limit: int = Query(default=1000, ge=1, le=5000)):
    _, _, G, _, risk_df = get_pipeline_data()
    vessel_names = dict(zip(risk_df["mmsi"].astype(str), risk_df["vessel_name"].astype(str)))
    edges = list(G.edges(data=True))
    optimizer = None
    aco_result = None
    if edges:
        source, target, _ = max(
            edges,
            key=lambda edge: (
                _number(edge[2].get("interaction_risk"), 0.5)
                * np.log1p(max(_number(edge[2].get("interaction_count"), 1), 0))
                / (_number(edge[2].get("avg_distance_nm"), 0.5) + 0.1)
            ),
        )
        optimizer = AntColonyPathOptimizer(
            G,
            num_ants=4,
            num_iterations=6,
            seed=42,
        )
        aco_result = optimizer.find_optimal_path(source, target, max_hops=4)
    max_pheromone = max(optimizer.pheromones.values(), default=1.0) if optimizer else 1.0

    def pheromone_for(source, target):
        if optimizer is None:
            return 0.0
        edge = (str(source), str(target))
        if not G.is_directed():
            edge = tuple(sorted(edge))
        return round(optimizer.pheromones.get(edge, 0.0) / max_pheromone, 4)

    paths = [
        {
            "source": str(source),
            "target": str(target),
            "source_name": vessel_names.get(str(source), str(source)),
            "target_name": vessel_names.get(str(target), str(target)),
            "interaction_type": data.get("interaction_type", "AIS_PROXIMITY"),
            "risk": _number(data.get("interaction_risk")),
            "count": int(_number(data.get("interaction_count"), 1)),
            "pheromone_score": pheromone_for(source, target),
        }
        for source, target, data in edges
    ]
    paths.sort(
        key=lambda path: (
            path["pheromone_score"],
            path["risk"],
            path["count"],
        ),
        reverse=True,
    )
    paths = paths[:limit]
    return {
        "paths": paths,
        "count": len(paths),
        "total_edges": len(edges),
        "aco_result": aco_result.to_dict() if aco_result else None,
    }


@app.get("/api/alerts")
def list_alerts():
    _, _, G, _, risk_df = get_pipeline_data()
    alerts = [
        {
            "id": f"ALT-{row['mmsi']}",
            "mmsi": str(row["mmsi"]),
            "vessel": str(row["vessel_name"]),
            "tier": row["risk_tier"],
            "probability": round(_number(row["composite_risk_score"]) * 100, 1),
            "zone": _vessel_payload(row, G, risk_df)["zone"],
            "status": "Needs analyst review",
        }
        for _, row in risk_df.iterrows()
        if row["risk_tier"] in {"RED", "YELLOW", "CRITICAL_MONITORING", "ELEVATED_ATTENTION"}
    ]
    return alerts[:100] + dispatched_alerts


@app.post("/api/alerts")
def create_alert(request: AlertRequest):
    _, _, G, _, risk_df = get_pipeline_data()
    matches = risk_df[risk_df["mmsi"].astype(str) == request.mmsi]
    if matches.empty:
        raise HTTPException(status_code=404, detail=f"Vessel MMSI {request.mmsi} not found.")
    vessel = _vessel_payload(matches.iloc[0], G, risk_df)
    alert = {
        "id": f"ALT-{request.mmsi}",
        "mmsi": request.mmsi,
        "vessel": vessel["vessel_name"],
        "tier": vessel["tier"],
        "probability": vessel["probability"],
        "zone": vessel["zone"],
        "message": request.message,
        "status": "Transmitted to Central Maritime Enforcement Station",
    }
    dispatched_alerts.insert(0, alert)
    return alert

@app.get("/api/metrics/summary")
@app.get("/api/analytics")
def get_metrics_summary():
    _, interactions_df, G, sna_df, risk_df = get_pipeline_data()
    
    tier_counts = risk_df["risk_tier"].value_counts().to_dict()
    flag_counts = risk_df["flag"].value_counts().to_dict()
    tier_colors = {"RED": "#ef4444", "YELLOW": "#f59e0b", "GREEN": "#10b981", "BLUE": "#3b82f6"}
    red_count = int(sum(tier_counts.get(tier, 0) for tier in ("RED", "CRITICAL_MONITORING")))
    yellow_count = int(sum(tier_counts.get(tier, 0) for tier in ("YELLOW", "ELEVATED_ATTENTION")))
    green_count = int(sum(tier_counts.get(tier, 0) for tier in ("GREEN", "MODERATE_INTERACTION")))
    blue_count = int(sum(tier_counts.get(tier, 0) for tier in ("BLUE", "BASELINE_LEGITIMATE")))
    timeline_totals = {}
    for _, row in risk_df.iterrows():
        weekly_counts = row.get("weekly_track_counts", {})
        if isinstance(weekly_counts, dict):
            for week, count in weekly_counts.items():
                timeline_totals[week] = timeline_totals.get(week, 0) + int(count)
    historical_timeline = [
        {"week": week, "observations": count}
        for week, count in sorted(timeline_totals.items())[-8:]
    ]
    return {
        "total_vessels": int(len(risk_df)),
        "total_interactions": int(G.number_of_edges()),
        "tier_distribution": [
            {"tier": tier, "count": int(tier_counts.get(tier, 0)), "color": tier_colors[tier]}
            for tier in ("RED", "YELLOW", "GREEN", "BLUE")
        ],
        "flag_distribution": [
            {"flag": str(flag), "count": int(count)}
            for flag, count in flag_counts.items()
        ],
        "historical_timeline": historical_timeline,
        "red_count": red_count,
        "yellow_count": yellow_count,
        "green_count": green_count,
        "blue_count": blue_count,
        "critical_count": red_count,
        "elevated_count": yellow_count,
        "moderate_count": green_count,
        "baseline_count": blue_count,
        "total_dark_gaps_reported": int(_number(risk_df["ais_gap_count"].sum())),
        "total_spoofing_incidents": int(_number(risk_df["spoofing_incident_count"].sum())),
        "top_risk_vessels": [
            _vessel_payload(row, G, risk_df)
            for _, row in risk_df.head(5).iterrows()
        ],
        "source_files": [Path(path).name for path in _pipeline_cache["source_files"]],
        "source_file_count": len(_pipeline_cache["source_files"]),
    }
