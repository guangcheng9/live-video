"""Build a single-config client entry without mixing plugin environments."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from livevideo.source_catalog import canonical_url


# Nox TVBox 20251016-2311 showed no categories for the old Pants PY site.
# Prefer X4's mostly native APIs while retaining that complete configuration's
# plugin environment; never combine plugin sites from different depots.
PREFERRED_CONFIG = "aggregator-custom-001-1"


def _read_config(catalog_dir: Path, relative: str) -> dict:
    path = (catalog_dir / relative).resolve()
    path.relative_to(catalog_dir.resolve())
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("accepted configuration must be a JSON object")
    return value


def _site_identity(site: dict) -> tuple[str, str]:
    api = str(site.get("api", ""))
    try:
        api = canonical_url(api)
    except ValueError:
        pass
    return str(site.get("type", "")), api


def _has_media(path: Path) -> bool:
    if not path.is_file():
        return False
    return any(line.strip().lower().startswith(("http://", "https://"))
               for line in path.read_text(encoding="utf-8-sig").splitlines())


def _write_json(path: Path, value: dict):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_client_config(catalog_dir: Path, accepted: list[dict], output: Path, base_url: str) -> dict:
    """Use one accepted aggregator config plus current accepted native APIs.

    ``accepted`` is the caller's freshly assessed admission set. Aggregator
    snapshots have already passed the build's hash and credential checks.
    Their structural admission does not imply that plugins or media play.
    """
    catalog_dir, output = Path(catalog_dir), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    base = base_url.rstrip("/") + "/"
    configs, manual = [], []
    rows = [row for row in accepted if row.get("admission", {}).get("eligible") is not False]
    for row in sorted(rows, key=lambda item: str(item.get("id", ""))):
        if row.get("owner") != "aggregator" or row.get("kind_group") != "config" or not row.get("snapshot"):
            continue
        payload = _read_config(catalog_dir, row["snapshot"])
        sites = payload.get("sites")
        if isinstance(sites, list) and sites:
            configs.append((row, payload))
            manual.append({"id": row["id"], "name": row["name"],
                           "url": base + row["snapshot"], "sites": len(sites),
                           "scope": "configuration_structure_only"})
        elif isinstance(payload.get("urls"), list):
            for index, child in enumerate(payload["urls"], 1):
                if isinstance(child, dict) and isinstance(child.get("url"), str):
                    manual.append({"id": str(row["id"]) + "/" + str(index),
                                   "name": row["name"] + " / " + str(child.get("name", "配置")),
                                   "url": child["url"], "scope": "depot_reference_only"})
    configs.sort(key=lambda item: (item[0]["id"] != PREFERRED_CONFIG, str(item[0]["id"])))
    selected = configs[0] if configs else None
    config = deepcopy(selected[1]) if selected else {"sites": []}
    original_sites = config.get("sites", [])
    used_keys = {str(site.get("key", "")) for site in original_sites}
    native, identities = [], set()
    automatic_count = 0
    for row in sorted(rows, key=lambda item: str(item.get("id", ""))):
        if row.get("owner") != "automatic" or row.get("kind_group") != "api" or not row.get("urls"):
            continue
        api = row["urls"][0]
        canonical_url(api)
        automatic_count += 1
        site = {"key": "auto__" + str(row["id"]), "name": row["name"], "type": 1,
                "api": api, "searchable": 1, "quickSearch": 1, "filterable": 1}
        identity = _site_identity(site)
        if identity in identities:
            continue
        key, suffix = site["key"], 2
        while site["key"] in used_keys:
            site["key"] = key + "_" + str(suffix)
            suffix += 1
        used_keys.add(site["key"])
        identities.add(identity)
        native.append(site)
    # Only exact API/type duplicates are replaced. Plugin fields and the one
    # selected configuration's global environment are otherwise preserved.
    retained = [site for site in original_sites if _site_identity(site) not in identities]
    config["sites"] = native + retained
    playlist = "aggregator-live.m3u" if _has_media(output / "aggregator-live.m3u") else "automatic-live.m3u"
    config["lives"] = [{"name": "聚合直播" if playlist.startswith("aggregator") else "自动获取直播",
                        "type": 0, "url": base + playlist}]
    selected_row = selected[0] if selected else None
    summary = {"schema_version": 1, "mode": "single_aggregator_config" if selected else "automatic_only",
               "config_url": base + "client-box.json",
               "selected_aggregator": ({"id": selected_row["id"], "name": selected_row["name"],
                                        "url": base + selected_row["snapshot"],
                                        "source_urls": selected_row.get("urls", [])} if selected_row else None),
               "aggregator_sites": len(original_sites), "aggregator_sites_retained": len(retained),
               "automatic_accepted_api_count": automatic_count, "automatic_sites_added_count": len(native),
               "sites": len(config["sites"]), "live_playlist": base + playlist,
               "scope": "聚合部分仅确认完整配置结构可解析；保留单份配置的插件环境，未承诺全部站点或节目可播。自动站来自当轮通过的准入集。",
               "configurations": manual}
    _write_json(output / "client-box.json", config)
    _write_json(output / "client-access.json", summary)
    return summary
