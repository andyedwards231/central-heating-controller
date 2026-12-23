import json
import re
import tomllib
from pathlib import Path


INTEGRATION_DIR = Path("custom_components/central_heating_controller")
BRAND_DIR = INTEGRATION_DIR / "brand"


def test_manifest_declares_copy_ready_config_flow() -> None:
    manifest = json.loads((INTEGRATION_DIR / "manifest.json").read_text())
    assert manifest["domain"] == "central_heating_controller"
    assert manifest["name"] == "Central Heating Controller"
    assert manifest["config_flow"] is True
    assert manifest["documentation"] == (
        "https://github.com/andyedwards231/central-heating-controller"
    )
    assert manifest["issue_tracker"] == (
        "https://github.com/andyedwards231/central-heating-controller/issues"
    )
    assert manifest["codeowners"] == ["@andyedwards231"]
    assert manifest["version"] == tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    assert manifest["iot_class"] == "local_push"
    assert manifest["integration_type"] == "service"
    assert manifest["requirements"] == []


def test_hacs_manifest_declares_display_name() -> None:
    hacs_manifest = json.loads(Path("hacs.json").read_text())
    assert hacs_manifest["name"] == "Central Heating Controller"
    assert hacs_manifest["homeassistant"] == "2026.9.3"


def test_brand_assets_are_valid_pngs_with_expected_dimensions() -> None:
    expected = {
        "icon.png": (256, 256),
        "icon@2x.png": (512, 512),
        "logo.png": (768, 256),
        "logo@2x.png": (1536, 512),
    }

    for filename, dimensions in expected.items():
        data = (BRAND_DIR / filename).read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert _png_size_and_color_type(data) == (*dimensions, 6)


def _png_size_and_color_type(data: bytes) -> tuple[int, int, int]:
    assert data[12:16] == b"IHDR"
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    color_type = data[25]
    return width, height, color_type


def test_localization_files_are_complete_and_equal() -> None:
    strings = json.loads((INTEGRATION_DIR / "strings.json").read_text())
    english = json.loads((INTEGRATION_DIR / "translations/en.json").read_text())

    assert strings == english


def test_manifest_loads_what_the_screen_needs() -> None:
    manifest = json.loads((INTEGRATION_DIR / "manifest.json").read_text())
    assert {"frontend", "http", "panel_custom", "websocket_api"} <= set(manifest["dependencies"])
    assert "recorder" in manifest["after_dependencies"]
    for name in ("panel.js", "figtree.woff2", "figtree-LICENSE.txt"):
        assert (INTEGRATION_DIR / "frontend" / name).stat().st_size


def test_readme_covers_every_setting_status_and_action() -> None:
    readme = Path("README.md").read_text()
    for heading in ("Installation", "Upgrading from 1.x", "Setup", "Comfort times", "Boost", "Learning and early start",
                    "Gas costs", "Setting the thermostat by hand", "Troubleshooting", "Removal"):
        assert re.search(rf"^##+ {re.escape(heading)}$", readme, re.MULTILINE), heading
    strings = json.loads((INTEGRATION_DIR / "strings.json").read_text())
    settings = strings["options"]["step"]["init"]["data"] | strings["options"]["step"]["settings"]["data"]
    services = re.findall(r"^(\w+):$", (INTEGRATION_DIR / "services.yaml").read_text(), re.MULTILINE)
    assert services == ["boost", "stop_boost", "set_comfort_times"]
    for name in [*settings, *strings["entity"]["sensor"]["status"]["state"],
                 *(f"central_heating_controller.{service}" for service in services)]:
        assert f"`{name}`" in readme, name
    assert "does not replace frost protection or manufacturer safety systems" in " ".join(readme.split())
    assert "schedule_entity" not in readme


def test_no_trace_of_the_schedule_helper_is_left() -> None:
    """Only the upgrade still knows the old settings, to remove them."""
    for path in INTEGRATION_DIR.rglob("*"):
        if path.suffix in {".py", ".json", ".yaml", ".js"} and path.name not in {"__init__.py", "const.py"}:
            text = path.read_text()
            assert "schedule_entity" not in text and "schedule.get_schedule" not in text, path
