import json

import pytest

from app.services import alerts, apps, gpu, sampler, smart


def test_everyone_shares_one_reading(monkeypatch):
    taken = []
    monkeypatch.setattr(sampler, "_latest", None)
    monkeypatch.setattr(sampler, "_take", lambda: taken.append(1) or {"n": len(taken)})
    assert [sampler.snapshot() for _ in range(5)] == [{"n": 1}] * 5


def row(t, cpu):
    return {"t": t, "cpu": cpu, "memory": 1.0, "temperature": None, "rx": 0, "tx": 0}


def test_history_is_thinned_by_averaging(monkeypatch):
    monkeypatch.setattr(sampler.time, "time", lambda: 1000.0)
    monkeypatch.setattr(sampler, "_history", [row(i, float(i)) for i in range(1000)])
    points = sampler.history(hours=1, points=100)
    assert len(points) == 100
    assert points[0]["cpu"] == 4.5 and points[-1]["t"] == 999
    assert points[0]["temperature"] is None


def reading(percent=10.0, temperature=40.0):
    return {"storage": {"volumes": [{"name": "data", "percent": percent}]},
            "cpu": {"temperature_c": temperature}}


def test_alerts():
    assert alerts.find(reading(), []) == []
    assert alerts.find(reading(temperature=None), []) == []
    found = alerts.find(reading(96.0, 95.0), [
        {"device": "/dev/sda", "status": "warning", "warnings": ["3 pending sectors"]},
        {"device": "/dev/sdb", "status": "fail", "warnings": []},
        {"device": "/dev/sdc", "status": "pass", "warnings": []}])
    assert [a["level"] for a in found] == ["danger", "danger", "warn", "warn"]
    assert "/dev/sdb" in found[0]["text"]


def test_the_endpoints_answer(api):
    assert api.get("/api/system/stats").json()["cpu"]["cores_logical"]
    assert "points" in api.get("/api/system/history?hours=1").json()
    assert isinstance(api.get("/api/system/alerts").json()["alerts"], list)


def test_scanning_one_drive_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(smart, "CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(smart, "scan_device",
                        lambda d: {"device": d, "status": "pass", "warnings": []})
    monkeypatch.setattr(smart, "list_devices", lambda: ["/dev/sda"])
    smart.scan(["/dev/sda", "/dev/gone"])
    assert set(json.loads(smart.CACHE_PATH.read_text())) == {"/dev/sda", "/dev/gone"}
    # A drive that was taken out is not reported any more.
    assert [d["device"] for d in smart.cached_drives()] == ["/dev/sda"]


def test_intel_frequency_is_read_from_the_card(tmp_path, monkeypatch):
    card = tmp_path / "class/drm/card0"
    (card / "device").mkdir(parents=True)
    (card / "device/vendor").write_text("0x8086\n")
    (card / "gt_cur_freq_mhz").write_text("600\n")
    (card / "gt_max_freq_mhz").write_text("1200\n")
    monkeypatch.setattr(gpu, "HOST_SYS", tmp_path)
    assert gpu._intel()[0]["utilization_percent"] == 50.0


@pytest.mark.parametrize("url", ["javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,x"])
def test_launcher_links_cannot_run_script(tmp_path, monkeypatch, url):
    path = tmp_path / "apps.yml"
    path.write_text(json.dumps({"apps": [{"name": "x", "url": url}]}))
    monkeypatch.setattr(apps, "APPS_CONFIG", path)
    assert apps.list_apps()["apps"] == []


def test_an_unreadable_apps_file_is_reported(tmp_path, monkeypatch):
    path = tmp_path / "apps.yml"
    path.write_bytes(b"\xff\xfe\x00bad")
    monkeypatch.setattr(apps, "APPS_CONFIG", path)
    assert "could not be read" in apps.list_apps()["error"]
