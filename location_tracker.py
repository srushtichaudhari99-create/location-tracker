import csv
import json
import math
import sys
import urllib.error
import urllib.request
import webbrowser
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple


BASE_DIR = Path(__file__).resolve().parent
HISTORY_PATH = BASE_DIR / "location_history.jsonl"
MAP_PATH = BASE_DIR / "map.html"


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_m = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * radius_m * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


@dataclass
class LocationPoint:
    timestamp: str
    lat: float
    lon: float
    city: str = "Unknown"
    country: str = "Unknown"
    source: str = "manual"
    label: str = ""


@dataclass
class Geofence:
    name: str
    lat: float
    lon: float
    radius_m: float


class LocationTracker:
    def __init__(
        self,
        history_path: Path = HISTORY_PATH,
        geofences: Optional[List[Geofence]] = None,
    ) -> None:
        self.history_path = Path(history_path)
        self.geofences: List[Geofence] = geofences or [
            Geofence("Home Base", 17.6599, 75.9064, 1500.0),
        ]
        self.history: List[LocationPoint] = []
        self._inside_state: Dict[str, bool] = {}
        self.load_history()

    def load_history(self) -> None:
        self.history.clear()
        if not self.history_path.exists():
            return
        for line in self.history_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            self.history.append(LocationPoint(**row))

    def append_point(self, point: LocationPoint) -> List[str]:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        with self.history_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(point)) + "\n")
        self.history.append(point)
        return self.evaluate_geofences(point)

    def fetch_ip_location(self, timeout: float = 6.0) -> LocationPoint:
        url = "http://ip-api.com/json/?fields=status,message,country,city,lat,lon"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("status") != "success":
                raise RuntimeError(data.get("message", "IP lookup failed"))
            return LocationPoint(
                timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                lat=float(data["lat"]),
                lon=float(data["lon"]),
                city=str(data.get("city") or "Unknown"),
                country=str(data.get("country") or "Unknown"),
                source="ip-api",
                label="IP Fix",
            )
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError, RuntimeError) as exc:
            raise RuntimeError(f"Unable to fetch IP geolocation: {exc}") from exc

    def evaluate_geofences(self, point: LocationPoint) -> List[str]:
        alerts: List[str] = []
        for gf in self.geofences:
            dist = haversine_meters(point.lat, point.lon, gf.lat, gf.lon)
            is_inside = dist <= gf.radius_m
            prev_inside = self._inside_state.get(gf.name)

            if prev_inside is None:
                status = "INSIDE" if is_inside else "OUTSIDE"
                alerts.append(f"[GEOFENCE {status}] {gf.name} ({dist:.0f}m / {gf.radius_m:.0f}m)")
            elif is_inside and not prev_inside:
                alerts.append(f"[ALERT: ENTERED] {gf.name} ({dist:.0f}m)")
            elif not is_inside and prev_inside:
                alerts.append(f"[ALERT: EXITED] {gf.name} ({dist:.0f}m)")

            self._inside_state[gf.name] = is_inside
        return alerts

    def export_csv(self, out_path: Path = BASE_DIR / "location_history.csv") -> Path:
        out_path = Path(out_path)
        with out_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f, fieldnames=["timestamp", "lat", "lon", "city", "country", "source", "label"]
            )
            writer.writeheader()
            for pt in self.history:
                writer.writerow(asdict(pt))
        return out_path

    def build_folium_map(self, out_path: Path = MAP_PATH) -> Path:
        try:
            import folium
        except ImportError as exc:
            raise RuntimeError(
                "Folium is not installed. Install it with: pip install folium"
            ) from exc

        if self.history:
            center = [self.history[-1].lat, self.history[-1].lon]
        elif self.geofences:
            center = [self.geofences[0].lat, self.geofences[0].lon]
        else:
            center = [17.6599, 75.9064]

        fmap = folium.Map(location=center, zoom_start=13, control_scale=True)

        # Draw geofences
        for gf in self.geofences:
            folium.Circle(
                location=[gf.lat, gf.lon],
                radius=gf.radius_m,
                popup=f"{gf.name} (r={gf.radius_m:.0f}m)",
                tooltip=gf.name,
                color="#2563eb",
                fill=True,
                fill_opacity=0.15,
            ).add_to(fmap)

        # Draw tracking route and markers
        coords: List[Tuple[float, float]] = []
        for idx, pt in enumerate(self.history, start=1):
            coords.append((pt.lat, pt.lon))
            is_latest = idx == len(self.history)
            popup_html = (
                f"<b>#{idx} {pt.label or pt.source}</b><br>"
                f"{pt.city}, {pt.country}<br>"
                f"({pt.lat:.5f}, {pt.lon:.5f})<br>"
                f"{pt.timestamp}"
            )
            folium.CircleMarker(
                location=[pt.lat, pt.lon],
                radius=8 if is_latest else 5,
                popup=popup_html,
                tooltip=f"#{idx}: {pt.city}",
                color="#dc2626" if is_latest else "#059669",
                fill=True,
                fill_opacity=0.9,
            ).add_to(fmap)

        if len(coords) >= 2:
            folium.PolyLine(coords, color="#dc2626", weight=3.5, opacity=0.85).add_to(fmap)

        out_path = Path(out_path)
        fmap.save(str(out_path))
        return out_path


def run_cli() -> None:
    tracker = LocationTracker()
    open_browser = "--open" in sys.argv

    while True:
        print("\n=== Location Tracker ===")
        print("1. Fetch Current IP Geolocation & Log")
        print("2. Add Manual / GPS Coordinate")
        print("3. Add Geofence Zone")
        print("4. View Location History")
        print("5. Export History to CSV")
        print("6. Generate Folium Map (map.html)")
        print("7. Exit")
        choice = input("Choose (1-7): ").strip()

        try:
            if choice == "1":
                pt = tracker.fetch_ip_location()
                alerts = tracker.append_point(pt)
                print(f"Logged: {pt.city}, {pt.country} ({pt.lat:.4f}, {pt.lon:.4f})")
                for a in alerts:
                    print(" ", a)
            elif choice == "2":
                lat = float(input("Latitude: "))
                lon = float(input("Longitude: "))
                city = input("City [Unknown]: ").strip() or "Unknown"
                country = input("Country [Unknown]: ").strip() or "Unknown"
                label = input("Label [GPS Fix]: ").strip() or "GPS Fix"
                pt = LocationPoint(
                    timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    lat=lat,
                    lon=lon,
                    city=city,
                    country=country,
                    source="gps",
                    label=label,
                )
                alerts = tracker.append_point(pt)
                print(f"Logged point #{len(tracker.history)}.")
                for a in alerts:
                    print(" ", a)
            elif choice == "3":
                name = input("Geofence name: ").strip()
                lat = float(input("Center Latitude: "))
                lon = float(input("Center Longitude: "))
                radius_m = float(input("Radius in meters [1000]: ") or "1000")
                tracker.geofences.append(Geofence(name, lat, lon, radius_m))
                print(f"Added geofence '{name}' ({radius_m}m).")
            elif choice == "4":
                if not tracker.history:
                    print("No location points logged yet.")
                else:
                    for i, pt in enumerate(tracker.history, start=1):
                        print(f"{i:>3}. {pt.timestamp} | ({pt.lat:.4f}, {pt.lon:.4f}) | {pt.city}, {pt.country} | {pt.source}")
            elif choice == "5":
                out = tracker.export_csv()
                print(f"Exported CSV to: {out}")
            elif choice == "6":
                out = tracker.build_folium_map()
                print(f"Saved Folium map to: {out}")
                if open_browser:
                    webbrowser.open(out.as_uri())
            elif choice == "7":
                break
            else:
                print("Invalid choice.")
        except Exception as exc:
            print(f"Error: {exc}")


if __name__ == "__main__":
    run_cli()