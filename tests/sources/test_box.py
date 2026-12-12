import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.collect.sources import box
from apps.collect.sources.http import SourceError

FIX = Path(__file__).parent / "fixtures" / "box"


def fx(name):
    return (FIX / name).read_text()


def test_parse_apt_upgradable():
    items = box.parse_apt_upgradable(fx("apt_upgradable.txt"))
    assert len(items) == 11
    assert items[0] == {
        "package": "libnss-systemd",
        "version": "255.4-1ubuntu8.19",
        "origin": "noble-updates",
        "security": False,
        "from_version": "255.4-1ubuntu8.18",
    }
    ssl = items[-1]
    assert ssl["package"] == "openssl"
    assert ssl["origin"] == "noble-updates,noble-security"
    assert ssl["security"] is True
    assert sum(i["security"] for i in items) == 1


def test_parse_apt_empty():
    assert box.parse_apt_upgradable("Listing...\n") == []


def test_parse_failed_units():
    assert box.parse_failed_units(fx("failed_units.txt")) == [
        "fabric-asgi.service",
        "nginx.service",
    ]
    assert box.parse_failed_units(fx("failed_units_empty.txt")) == []


def test_parse_df():
    assert box.parse_df(fx("df.txt")) == {"mount": "/", "used_pct": 44}


def test_parse_df_no_root_row():
    with pytest.raises(SourceError):
        box.parse_df("Filesystem 1024-blocks Used Available Capacity Mounted on\n")


def test_parse_meminfo():
    assert box.parse_meminfo(fx("meminfo.txt")) == {
        "total_mb": 7816,
        "available_mb": 3882,
    }


def test_collect_box_non_linux_raises(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(SourceError, match="only runs on Linux"):
        box.collect_box()


def _fake_run(outputs, calls):
    def run(cmd, **kw):
        calls.append((cmd, kw))
        code, out, err = outputs[cmd[0]]
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)

    return run


def _patch(monkeypatch, tmp_path, outputs, calls):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", _fake_run(outputs, calls))
    mem = tmp_path / "meminfo"
    mem.write_text(fx("meminfo.txt"))
    monkeypatch.setattr(box, "MEMINFO", mem)
    monkeypatch.setattr(box, "REBOOT_REQUIRED", tmp_path / "reboot-required")
    monkeypatch.setattr(box, "REBOOT_PKGS", tmp_path / "reboot-required.pkgs")
    monkeypatch.setattr(box, "NEEDRESTART", tmp_path / "needrestart")
    monkeypatch.setattr(box, "DB_BACKUP", tmp_path / "db-backup")
    monkeypatch.setattr(box, "SNAPSHOTS", tmp_path / "snapshots")


def _ok():
    return {
        "apt": (0, fx("apt_upgradable.txt"), ""),
        "systemctl": (0, fx("failed_units.txt"), ""),
        "df": (0, fx("df.txt"), ""),
    }


def test_collect_box(monkeypatch, tmp_path):
    calls = []
    _patch(monkeypatch, tmp_path, _ok(), calls)
    (tmp_path / "reboot-required").write_text("*** System restart required ***\n")
    (tmp_path / "reboot-required.pkgs").write_text("linux-image-6.8\nlibc6\n")
    data = box.collect_box()
    assert len(data["apt"]) == 11
    assert data["reboot_required"] is True
    assert data["reboot_pkgs"] == ["linux-image-6.8", "libc6"]
    assert data["failed_units"] == ["fabric-asgi.service", "nginx.service"]
    assert data["disk"]["used_pct"] == 44
    assert data["memory"]["total_mb"] == 7816
    assert len(calls) == 3
    for cmd, kw in calls:
        assert isinstance(cmd, list)
        assert kw["env"]["LC_ALL"] == "C"
        assert kw["timeout"] == 60
        assert not kw.get("shell")


def test_collect_box_no_reboot(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path, _ok(), [])
    data = box.collect_box()
    assert data["reboot_required"] is False
    assert data["reboot_pkgs"] == []


def test_collect_box_command_failure(monkeypatch, tmp_path):
    outputs = _ok()
    outputs["apt"] = (100, "", "E: " + "x" * 500)
    _patch(monkeypatch, tmp_path, outputs, [])
    with pytest.raises(SourceError, match="apt exited 100") as ei:
        box.collect_box()
    assert len(str(ei.value)) < 260


def test_child_env_is_minimal(monkeypatch, tmp_path):
    monkeypatch.setenv("FLEET_GITHUB_READ_TOKEN", "ghp_secret")
    monkeypatch.setenv("DB_PASSWORD", "dbsecret")
    calls = []
    _patch(monkeypatch, tmp_path, _ok(), calls)
    box.collect_box()
    for _cmd, kw in calls:
        assert set(kw["env"]) == {"PATH", "LC_ALL"}


def test_stderr_is_logged_not_stored(monkeypatch, tmp_path, caplog):
    outputs = _ok()
    outputs["apt"] = (100, "", "E: secret-detail")
    _patch(monkeypatch, tmp_path, outputs, [])
    with caplog.at_level("WARNING", logger="apps.collect.sources.box"):
        with pytest.raises(SourceError) as ei:
            box.collect_box()
    assert str(ei.value) == "apt exited 100"
    assert "secret-detail" in caplog.text


def test_parse_needrestart():
    data = box.parse_needrestart(fx("needrestart.txt"))
    assert data == {
        "services": [
            "nginx.service",
            "postgresql@16-main.service",
            "tm-gunicorn.service",
        ],
        "kernel": "current",
    }


def test_parse_needrestart_drops_odd_names_and_maps_kernel():
    lines = [
        "NEEDRESTART-KSTA: 3",
        "NEEDRESTART-SVC: ok.service",
        "NEEDRESTART-SVC: ok.service",
        "NEEDRESTART-SVC: bad name; rm -rf /",
        "NEEDRESTART-SVC: `x`.service",
    ]
    data = box.parse_needrestart("\n".join(lines))
    assert data == {"services": ["ok.service"], "kernel": "pending"}
    assert box.parse_needrestart("NEEDRESTART-KSTA: 0")["kernel"] == "unknown"
    assert box.parse_needrestart("") == {"services": [], "kernel": "unknown"}


def test_collect_box_needrestart(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path, _ok(), [])
    assert box.collect_box()["needrestart"] is None  # timer not installed
    (tmp_path / "needrestart").write_text(fx("needrestart.txt"))
    data = box.collect_box()["needrestart"]
    assert data["services"][0] == "nginx.service"
    assert data["kernel"] == "current"
    assert data["checked_at"].endswith("+00:00")


# --- backups (files written by root timers, read only here) -----------------


def test_parse_db_backup():
    assert box.parse_db_backup(fx("db_backup.txt")) == {
        "result": "success",
        "exit": "exited/0",
        "finished": "2026-12-13T02:05:12+00:00",
    }


def test_parse_db_backup_failure_and_odd_exit():
    text = "result=exit-code\nexit=bad value; rm\nfinished=2026-12-13T02:05:12Z\n"
    assert box.parse_db_backup(text) == {
        "result": "exit-code",
        "exit": "",
        "finished": "2026-12-13T02:05:12+00:00",
    }


@pytest.mark.parametrize(
    "text",
    [
        "",
        "garbage\x00\x01",
        "exit=exited/0\nfinished=2026-12-13T02:05:12Z\n",  # no result
        "result=success\n",  # no finished
        "result=success\nfinished=yesterday\n",
        "result=succ ess!\nfinished=2026-12-13T02:05:12Z\n",
        "result=success\nfinished=2026-12-13T02:05:12\n",  # naive timestamp
    ],
)
def test_parse_db_backup_garbled(text):
    with pytest.raises(SourceError, match="db-backup"):
        box.parse_db_backup(text)


def test_parse_snapshots():
    assert box.parse_snapshots(fx("snapshots.json")) == {
        "checked_at": "2026-12-13T08:00:03+00:00",
        "error": "",
        "policy_state": "ENABLED",
        "policy_status": "ENABLED",
        "latest": {
            "id": "snap-0123456789abcdef0",
            "state": "completed",
            "start_time": "2026-12-13T02:31:10+00:00",
        },
        "count": 1,
    }


def test_parse_snapshots_latest_null_and_error():
    data = box.parse_snapshots(
        '{"checked_at": "2026-12-13T08:00:03Z", "policy_state": "ERROR",'
        ' "policy_status": "role cannot be assumed", "latest": null, "count": 0}'
    )
    assert data["latest"] is None and data["count"] == 0
    assert data["policy_state"] == "ERROR"
    message = "AccessDenied" + chr(7) + " " + "x" * 400  # a control character
    failed = box.parse_snapshots(
        json.dumps({"checked_at": "2026-12-13T08:00:03Z", "error": message})
    )
    assert failed["error"].startswith("AccessDenied x")
    assert len(failed["error"]) == 200
    assert failed["latest"] is None and failed["policy_state"] == ""


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{not json",
        "[]",
        '{"policy_state": "ENABLED"}',  # no checked_at
        '{"checked_at": "soon"}',
        '{"checked_at": "2026-12-13T08:00:03Z", "latest": "snap-1"}',
        '{"checked_at": "2026-12-13T08:00:03Z", "latest": {"state": "completed"}}',
        '{"checked_at": "2026-12-13T08:00:03Z", "count": "one"}',
        '{"checked_at": "2026-12-13T08:00:03Z", "policy_state": 3}',
    ],
)
def test_parse_snapshots_garbled(text):
    with pytest.raises(SourceError, match="snapshots"):
        box.parse_snapshots(text)


def test_collect_box_backups(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path, _ok(), [])
    # Timers not run yet: both unknown, not an error.
    assert box.collect_box()["backups"] == {"db_dumps": None, "snapshots": None}
    (tmp_path / "db-backup").write_text(fx("db_backup.txt"))
    (tmp_path / "snapshots").write_text(fx("snapshots.json"))
    data = box.collect_box()["backups"]
    assert data["db_dumps"]["result"] == "success"
    assert data["snapshots"]["latest"]["state"] == "completed"


def test_collect_box_garbled_backup_file_fails(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path, _ok(), [])
    (tmp_path / "snapshots").write_text("{oops")
    with pytest.raises(SourceError, match="snapshots"):
        box.collect_box()


def test_collect_box_unreadable_backup_file_fails(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path, _ok(), [])
    (tmp_path / "db-backup").mkdir()  # reading a directory raises an OSError
    with pytest.raises(SourceError, match="db-backup file unreadable"):
        box.collect_box()
