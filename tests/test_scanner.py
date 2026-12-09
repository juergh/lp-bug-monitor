"""Tests for incremental scan updates and state transitions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, PropertyMock

import pytest

from lp_bug_monitor.scanner import (
    ALL_LAUNCHPAD_STATUSES,
    BugRecord,
    TaskRecord,
    build_fallback_task_records,
    detect_activity_after_incomplete,
    extract_bug_record,
    extract_package_name,
    extract_series_name,
    prune_stale_bugs,
    scan_full,
    scan_incremental,
    short_error,
)


def make_lp_task(target: str, status: str, is_complete: bool) -> MagicMock:
    """Build a Launchpad-like bug task mock for probing tests."""
    task = MagicMock()
    task.bug_target_name = target
    task.bug_target_display_name = target
    task.status = status
    task.is_complete = is_complete
    task.importance = "Undecided"
    task.assignee = None
    task.web_link = f"https://bugs.launchpad.net/ubuntu/+source/{target.split(' ')[0]}/+bug/1"
    task.date_created = None
    task.date_closed = None
    return task


def test_scan_incremental_removes_newly_closed_bugs():
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    # Existing state with bug 100
    existing_bugs = {
        "100": {
            "id": 100,
            "title": "Existing Bug",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "In Progress",
                    "is_complete": False,
                }
            ],
        }
    }

    # Simulate bug 100 now having all tasks closed
    closed_task_1 = MagicMock()
    closed_task_1.bug_target_name = "linux-firmware (Ubuntu)"
    closed_task_1.bug_target_display_name = "linux-firmware (Ubuntu)"
    closed_task_1.status = "Fix Released"
    closed_task_1.is_complete = True
    closed_task_1.assignee = None
    closed_task_1.web_link = "https://bugs.launchpad.net/bugs/100"
    closed_task_1.date_created = None
    closed_task_1.date_closed = None

    bug_100 = MagicMock()
    bug_100.id = 100
    bug_100.title = "Existing Bug"
    bug_100.duplicate_of_link = None
    bug_100.bug_tasks = [closed_task_1]
    bug_100.activity = []

    modified_task = MagicMock()
    modified_task.bug = bug_100
    sp_mock.searchTasks.return_value = [modified_task]

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    # Bug 100 should be removed from updated state
    assert "100" not in updated
    assert len(updated) == 0


def test_scan_incremental_adds_new_bug():
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    existing_bugs = {}

    open_task = MagicMock()
    open_task.bug_target_name = "linux-firmware (Ubuntu)"
    open_task.bug_target_display_name = "linux-firmware (Ubuntu)"
    open_task.status = "New"
    open_task.is_complete = False
    open_task.assignee = None
    open_task.web_link = "https://bugs.launchpad.net/bugs/200"
    open_task.date_created = None
    open_task.date_closed = None

    bug_200 = MagicMock()
    bug_200.id = 200
    bug_200.title = "Brand New Bug"
    bug_200.web_link = "https://bugs.launchpad.net/bugs/200"
    bug_200.duplicate_of_link = None
    bug_200.bug_tasks = [open_task]
    bug_200.activity = []
    bug_200.date_created = datetime.now(UTC)
    bug_200.date_last_updated = datetime.now(UTC)
    bug_200.date_last_message = None
    bug_200.owner = None
    bug_200.tags = []

    modified_task = MagicMock()
    modified_task.bug = bug_200
    sp_mock.searchTasks.return_value = [modified_task]

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    assert "200" in updated
    assert updated["200"]["title"] == "Brand New Bug"
    assert len(updated["200"]["tasks"]) == 1
    assert updated["200"]["tasks"][0]["status"] == "New"


def test_task_record_importance():
    t = TaskRecord(
        target="linux-firmware (Ubuntu)",
        target_display="Ubuntu",
        status="New",
        is_complete=False,
        importance="High",
    )
    d = t.to_dict()
    assert d["importance"] == "High"
    restored = TaskRecord.from_dict(d)
    assert restored.importance == "High"


def test_bug_record_activity_after_incomplete_roundtrip():
    b = BugRecord(
        id=300,
        title="Incomplete test bug",
        web_link="https://bugs.launchpad.net/bugs/300",
        package="linux-firmware",
        has_activity_after_incomplete=True,
    )
    d = b.to_dict()
    assert d["has_activity_after_incomplete"] is True
    restored = BugRecord.from_dict(d)
    assert restored.has_activity_after_incomplete is True


def test_detect_activity_after_incomplete():
    now = datetime(2026, 10, 14, 12, 0, 0, tzinfo=UTC)
    incomplete_time = now - timedelta(hours=2)

    task = TaskRecord(
        target="linux-firmware (Ubuntu)",
        target_display="Ubuntu",
        status="Incomplete",
        is_complete=False,
    )

    act_entry = MagicMock()
    act_entry.whatchanged = "status: linux-firmware (Ubuntu)"
    act_entry.newvalue = "Incomplete"
    act_entry.datechanged = incomplete_time

    # Bug with a comment posted after it was marked incomplete
    bug_with_reply = MagicMock()
    bug_with_reply.activity = [act_entry]
    bug_with_reply.date_last_message = incomplete_time + timedelta(hours=1)
    bug_with_reply.date_last_updated = incomplete_time + timedelta(hours=1)

    assert detect_activity_after_incomplete(bug_with_reply, [task]) is True

    # Bug where no comment or activity occurred after incomplete
    bug_without_reply = MagicMock()
    bug_without_reply.activity = [act_entry]
    bug_without_reply.date_last_message = incomplete_time - timedelta(days=1)
    bug_without_reply.date_last_updated = incomplete_time

    assert detect_activity_after_incomplete(bug_without_reply, [task]) is False


def test_extract_series_name():
    assert extract_series_name("linux-firmware (Ubuntu Noble)") == "noble"
    assert extract_series_name("linux-firmware (Ubuntu Jammy)") == "jammy"
    assert extract_series_name("linux-firmware (Ubuntu)") is None
    assert extract_series_name("upstream") is None

    mock_task = MagicMock()
    mock_task.distro_series.name = "focal"
    assert extract_series_name(lp_task=mock_task) == "focal"

    mock_link_task = MagicMock()
    mock_link_task.distro_series = None
    mock_link_task.distro_series_link = "https://api.launchpad.net/1.0/ubuntu/plucky"
    assert extract_series_name(lp_task=mock_link_task) == "plucky"


def test_task_record_series():
    t = TaskRecord(
        target="linux-firmware (Ubuntu Noble)",
        target_display="Noble",
        status="In Progress",
        is_complete=False,
        series="noble",
    )
    d = t.to_dict()
    assert d["series"] == "noble"
    restored = TaskRecord.from_dict(d)
    assert restored.series == "noble"

    # Backward compatibility fallback from target string
    legacy_dict = {
        "target": "linux-firmware (Ubuntu Jammy)",
        "target_display": "Jammy",
        "status": "In Progress",
        "is_complete": False,
    }
    legacy_task = TaskRecord.from_dict(legacy_dict)
    assert legacy_task.series == "jammy"


def test_bug_record_open_series():
    t_noble = TaskRecord(
        target="linux-firmware (Ubuntu Noble)",
        target_display="Noble",
        status="In Progress",
        is_complete=False,
        series="noble",
    )
    t_jammy = TaskRecord(
        target="linux-firmware (Ubuntu Jammy)",
        target_display="Jammy",
        status="Fix Released",
        is_complete=True,
        series="jammy",
    )
    t_distro = TaskRecord(
        target="linux-firmware (Ubuntu)",
        target_display="Ubuntu",
        status="Fix Released",
        is_complete=True,
        series=None,
    )
    bug = BugRecord(
        id=500,
        title="Series bug",
        web_link="https://bugs.launchpad.net/bugs/500",
        package="linux-firmware",
        tasks=[t_noble, t_jammy, t_distro],
    )
    assert bug.open_series == ["noble"]
    assert bug.all_series == ["jammy", "noble"]


def test_extract_package_name():
    assert extract_package_name("linux-firmware (Ubuntu)") == "linux-firmware"
    assert extract_package_name("linux-firmware-intel-wireless (Ubuntu Noble)") == "linux-firmware-intel-wireless"
    assert extract_package_name("linux (Ubuntu)") == "linux"
    assert extract_package_name("upstream") is None
    assert extract_package_name("") is None

    mock_task = MagicMock()
    mock_task.source_package_name = "linux-firmware-intel-graphics"
    assert extract_package_name(lp_task=mock_task) == "linux-firmware-intel-graphics"


def test_scan_incremental_drops_stale_retargeted_package():
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    # Bug 2160682 previously was recorded under linux-firmware
    existing_bugs = {
        "2160682": {
            "id": 2160682,
            "title": "Retargeted bug",
            "package": "linux-firmware",
            "packages": ["linux-firmware"],
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Incomplete",
                    "is_complete": False,
                }
            ],
        }
    }

    # On Launchpad, the task was retargeted to linux-firmware-intel-wireless
    retargeted_task = MagicMock()
    retargeted_task.bug_target_name = "linux-firmware-intel-wireless (Ubuntu)"
    retargeted_task.bug_target_display_name = "linux-firmware-intel-wireless (Ubuntu)"
    retargeted_task.status = "Incomplete"
    retargeted_task.is_complete = False
    retargeted_task.assignee = None
    retargeted_task.web_link = "https://bugs.launchpad.net/bugs/2160682"
    retargeted_task.date_created = None
    retargeted_task.date_closed = None

    bug_retargeted = MagicMock()
    bug_retargeted.id = 2160682
    bug_retargeted.title = "Retargeted bug"
    bug_retargeted.web_link = "https://bugs.launchpad.net/bugs/2160682"
    bug_retargeted.duplicate_of_link = None
    bug_retargeted.bug_tasks = [retargeted_task]
    bug_retargeted.activity = []
    bug_retargeted.date_created = datetime.now(UTC)
    bug_retargeted.date_last_updated = datetime.now(UTC)
    bug_retargeted.date_last_message = None
    bug_retargeted.owner = None
    bug_retargeted.tags = []

    modified_task = MagicMock()
    modified_task.bug = bug_retargeted
    sp_mock.searchTasks.return_value = [modified_task]

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware", "linux-firmware-intel-wireless"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    assert "2160682" in updated
    assert updated["2160682"]["package"] == "linux-firmware-intel-wireless"
    assert updated["2160682"]["packages"] == ["linux-firmware-intel-wireless"]


def test_extract_bug_record_filters_stale_packages():
    open_task = MagicMock()
    open_task.bug_target_name = "linux-firmware-intel-wireless (Ubuntu Noble)"
    open_task.bug_target_display_name = "Noble"
    open_task.status = "Incomplete"
    open_task.is_complete = False
    open_task.assignee = None
    open_task.web_link = ""
    open_task.date_created = None
    open_task.date_closed = None

    lp_bug = MagicMock()
    lp_bug.id = 2160682
    lp_bug.title = "Firmware bug"
    lp_bug.web_link = "https://bugs.launchpad.net/bugs/2160682"
    lp_bug.duplicate_of_link = None
    lp_bug.bug_tasks = [open_task]
    lp_bug.activity = []
    lp_bug.date_created = datetime.now(UTC)
    lp_bug.date_last_updated = datetime.now(UTC)
    lp_bug.date_last_message = None
    lp_bug.owner = None
    lp_bug.tags = []

    # Suppose matched_packages had stale linux-firmware along with intel-wireless
    record = extract_bug_record(
        lp_bug,
        matched_packages={"linux-firmware", "linux-firmware-intel-wireless"},
    )
    assert record is not None
    assert record.package == "linux-firmware-intel-wireless"
    assert record.packages == ["linux-firmware-intel-wireless"]


def test_scan_incremental_prunes_existing_bug_marked_duplicate():
    """Bug marked as duplicate: its tasks don't change, so it never shows up in
    the modified-since query. The prune pass must remove it from state."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None
    sp_mock.searchTasks.return_value = []

    existing_bugs = {
        "2141209": {
            "id": 2141209,
            "title": "no sound after update",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Confirmed",
                    "is_complete": False,
                }
            ],
        }
    }

    lp_mock = MagicMock()
    dupe_bug = MagicMock()
    dupe_bug.duplicate_of_link = "https://api.launchpad.net/1.0/bugs/2141223"
    lp_mock.load.return_value = dupe_bug

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
        lp=lp_mock,
    )

    assert "2141209" not in updated
    assert len(updated) == 0
    lp_mock.load.assert_called_once_with("/bugs/2141209")


def test_scan_incremental_probe_keeps_non_duplicate_bugs():
    """Existing bugs that were not modified and are not duplicates stay in state."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None
    sp_mock.searchTasks.return_value = []

    existing_bugs = {
        "200": {
            "id": 200,
            "title": "Still active",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Confirmed",
                    "is_complete": False,
                }
            ],
        }
    }

    lp_mock = MagicMock()
    open_bug = MagicMock()
    open_bug.duplicate_of_link = None
    open_bug.bug_tasks = [make_lp_task("linux-firmware (Ubuntu)", "Confirmed", False)]
    lp_mock.load.return_value = open_bug

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
        lp=lp_mock,
    )

    assert "200" in updated


def test_scan_incremental_does_not_probe_refreshed_bugs():
    """Bugs refreshed by the modified-since query must not be probed again by
    the prune pass (state keys are strings, query results are int-keyed)."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    open_task = MagicMock()
    open_task.bug_target_name = "linux-firmware (Ubuntu)"
    open_task.bug_target_display_name = "linux-firmware (Ubuntu)"
    open_task.status = "Confirmed"
    open_task.is_complete = False
    open_task.assignee = None
    open_task.web_link = "https://bugs.launchpad.net/bugs/200"
    open_task.date_created = None
    open_task.date_closed = None

    bug_200 = MagicMock()
    bug_200.id = 200
    bug_200.title = "Refreshed bug"
    bug_200.web_link = "https://bugs.launchpad.net/bugs/200"
    bug_200.duplicate_of_link = None
    bug_200.bug_tasks = [open_task]
    bug_200.activity = []
    bug_200.date_created = datetime.now(UTC)
    bug_200.date_last_updated = datetime.now(UTC)
    bug_200.date_last_message = None
    bug_200.owner = None
    bug_200.tags = []

    modified_task = MagicMock()
    modified_task.bug = bug_200
    sp_mock.searchTasks.return_value = [modified_task]

    existing_bugs = {
        "200": {
            "id": 200,
            "title": "Refreshed bug",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Confirmed",
                    "is_complete": False,
                }
            ],
        }
    }

    lp_mock = MagicMock()

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
        lp=lp_mock,
    )

    assert "200" in updated
    lp_mock.load.assert_not_called()


def test_scan_incremental_without_lp_skips_probe_pass():
    """Without an lp handle, unrefreshed bugs are left untouched (old behavior)."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None
    sp_mock.searchTasks.return_value = []

    existing_bugs = {
        "200": {
            "id": 200,
            "title": "Untouched",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Confirmed",
                    "is_complete": False,
                }
            ],
        }
    }

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    assert "200" in updated


def test_scan_incremental_drops_refreshed_bug_marked_duplicate():
    """A dupe bug that does show up in the modified-since query is dropped directly."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    existing_bugs = {
        "300": {
            "id": 300,
            "title": "Was active",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Confirmed",
                    "is_complete": False,
                }
            ],
        }
    }

    dupe_task = MagicMock()
    dupe_task.bug_target_name = "linux-firmware (Ubuntu)"
    dupe_task.bug_target_display_name = "linux-firmware (Ubuntu)"
    dupe_task.status = "Confirmed"
    dupe_task.is_complete = False
    dupe_task.assignee = None
    dupe_task.web_link = "https://bugs.launchpad.net/bugs/300"
    dupe_task.date_created = None
    dupe_task.date_closed = None

    bug_300 = MagicMock()
    bug_300.id = 300
    bug_300.title = "Was active"
    bug_300.duplicate_of_link = "https://api.launchpad.net/1.0/bugs/301"
    bug_300.bug_tasks = [dupe_task]
    bug_300.activity = []

    modified_task = MagicMock()
    modified_task.bug = bug_300
    sp_mock.searchTasks.return_value = [modified_task]

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    assert "300" not in updated
    assert len(updated) == 0


def test_prune_stale_bugs_detects_duplicates_and_ignores_errors():
    lp_mock = MagicMock()

    def load_side_effect(path):
        if path == "/bugs/1":
            bug = MagicMock()
            bug.duplicate_of_link = "https://api.launchpad.net/1.0/bugs/99"
            return bug
        if path == "/bugs/2":
            bug = MagicMock()
            bug.duplicate_of_link = None
            bug.bug_tasks = [make_lp_task("linux-firmware (Ubuntu)", "Confirmed", False)]
            return bug
        if path == "/bugs/3":
            raise RuntimeError("boom")
        raise AssertionError(f"unexpected load: {path}")

    lp_mock.load.side_effect = load_side_effect

    result = prune_stale_bugs(lp_mock, [1, 2, 3], ["linux-firmware"])
    assert result == ["1"]


def test_prune_stale_bugs_prunes_retargeted_bug():
    """A bug whose only open task was retargeted to an unmonitored package
    (e.g. linux-firmware -> linux) must be pruned from state."""
    lp_mock = MagicMock()
    retargeted_bug = MagicMock()
    retargeted_bug.duplicate_of_link = None
    retargeted_bug.bug_tasks = [make_lp_task("linux (Ubuntu)", "New", False)]
    lp_mock.load.return_value = retargeted_bug

    result = prune_stale_bugs(lp_mock, [2171012], ["linux-firmware", "linux-firmware-intel-graphics"])
    assert result == ["2171012"]


def test_prune_stale_bugs_keeps_bug_with_open_monitored_task():
    lp_mock = MagicMock()
    active_bug = MagicMock()
    active_bug.duplicate_of_link = None
    active_bug.bug_tasks = [
        make_lp_task("linux (Ubuntu)", "New", False),
        make_lp_task("linux-firmware (Ubuntu noble)", "Confirmed", False),
    ]
    lp_mock.load.return_value = active_bug

    result = prune_stale_bugs(lp_mock, [100], ["linux-firmware"])
    assert result == []


def test_prune_stale_bugs_prunes_fully_closed_bug():
    lp_mock = MagicMock()
    closed_bug = MagicMock()
    closed_bug.duplicate_of_link = None
    closed_bug.bug_tasks = [make_lp_task("linux-firmware (Ubuntu)", "Fix Released", True)]
    lp_mock.load.return_value = closed_bug

    result = prune_stale_bugs(lp_mock, [100], ["linux-firmware"])
    assert result == ["100"]


def test_scan_incremental_prunes_retargeted_bug():
    """Bug retargeted away from the monitored package: its task no longer
    matches the modified-since queries, so the prune pass must remove it."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None
    sp_mock.searchTasks.return_value = []

    existing_bugs = {
        "2171012": {
            "id": 2171012,
            "title": "Mac mini 2014 intel i5 tries to instell nvidia drivers and panics.",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "New",
                    "is_complete": False,
                }
            ],
        }
    }

    lp_mock = MagicMock()
    retargeted_bug = MagicMock()
    retargeted_bug.duplicate_of_link = None
    retargeted_bug.bug_tasks = [make_lp_task("linux (Ubuntu)", "New", False)]
    lp_mock.load.return_value = retargeted_bug

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
        lp=lp_mock,
    )

    assert "2171012" not in updated
    assert len(updated) == 0
    lp_mock.load.assert_called_once_with("/bugs/2171012")


def test_prune_stale_bugs_prunes_ignored_tag_bug():
    lp_mock = MagicMock()
    tracking_bug = MagicMock()
    tracking_bug.duplicate_of_link = None
    tracking_bug.bug_tasks = [make_lp_task("linux-firmware (Ubuntu)", "Confirmed", False)]
    tracking_bug.tags = ["kernel-release-tracking-bug"]
    lp_mock.load.return_value = tracking_bug

    result = prune_stale_bugs(lp_mock, [100], ["linux-firmware"])
    assert result == ["100"]


def test_scan_incremental_drops_refreshed_bug_with_ignored_tag():
    """A bug that gains an ignored tag and shows up in modified-since is dropped."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    existing_bugs = {
        "400": {
            "id": 400,
            "title": "Was active",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Confirmed",
                    "is_complete": False,
                }
            ],
        }
    }

    tracking_task = make_lp_task("linux-firmware (Ubuntu)", "Confirmed", False)
    bug_400 = MagicMock()
    bug_400.id = 400
    bug_400.title = "Tracking bug"
    bug_400.duplicate_of_link = None
    bug_400.bug_tasks = [tracking_task]
    bug_400.activity = []
    bug_400.tags = ["kernel-release-tracking-bug"]

    modified_task = MagicMock()
    modified_task.bug = bug_400
    sp_mock.searchTasks.return_value = [modified_task]

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    assert "400" not in updated
    assert len(updated) == 0


def test_scan_incremental_prunes_existing_bug_tagged_kernel_release_tracking():
    """An unrefreshed bug tagged kernel-release-tracking-bug is pruned via probe."""
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None
    sp_mock.searchTasks.return_value = []

    existing_bugs = {
        "500": {
            "id": 500,
            "title": "Unrefreshed tracking bug",
            "package": "linux-firmware",
            "tasks": [
                {
                    "target": "linux-firmware (Ubuntu)",
                    "status": "Confirmed",
                    "is_complete": False,
                }
            ],
        }
    }

    lp_mock = MagicMock()
    tracking_bug = MagicMock()
    tracking_bug.duplicate_of_link = None
    tracking_bug.bug_tasks = [make_lp_task("linux-firmware (Ubuntu)", "Confirmed", False)]
    tracking_bug.tags = ["kernel-release-tracking-bug"]
    lp_mock.load.return_value = tracking_bug

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-firmware"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
        lp=lp_mock,
    )

    assert "500" not in updated
    assert len(updated) == 0
    lp_mock.load.assert_called_once_with("/bugs/500")


class UnreadableTasks:
    """Stand-in for a bug_tasks collection that Launchpad refuses to serve anonymously."""

    def __iter__(self):
        raise Exception(
            "HTTP Error 401: Unauthorized\nResponse body:\n"
            "b\"(<Person ubuntu-advantage (ubuntu-advantage)>, 'name', 'launchpad.LimitedView')\""
        )


def make_unreadable_bug(bug_id: int) -> MagicMock:
    """Build a bug whose full task list raises (e.g. CVE tracker bugs with private ESM tasks)."""
    bug = MagicMock()
    bug.id = bug_id
    bug.title = f"CVE-2026-{bug_id}"
    bug.web_link = f"https://bugs.launchpad.net/bugs/{bug_id}"
    bug.duplicate_of_link = None
    bug.bug_tasks = UnreadableTasks()
    bug.activity = []
    bug.date_created = datetime.now(UTC)
    bug.date_last_updated = datetime.now(UTC)
    bug.date_last_message = None
    bug.owner = None
    bug.tags = []
    return bug


def test_short_error_returns_first_line():
    assert short_error(Exception("HTTP Error 401: Unauthorized\nResponse headers:\n---")) == (
        "HTTP Error 401: Unauthorized"
    )
    assert short_error(Exception("")) == "Exception"


def test_extract_bug_record_uses_fallback_tasks_when_task_list_unreadable():
    bug = make_unreadable_bug(700)
    fallback = [
        make_lp_task("linux-raspi (Ubuntu)", "Deferred", False),
        make_lp_task("linux-raspi (Ubuntu Noble)", "New", False),
    ]

    record = extract_bug_record(bug, {"linux-raspi"}, fallback_tasks=fallback)

    assert record is not None
    assert record.packages == ["linux-raspi"]
    assert sorted(t.target for t in record.tasks) == ["linux-raspi (Ubuntu Noble)", "linux-raspi (Ubuntu)"]
    assert record.open_series == ["noble"]


def test_extract_bug_record_fallback_all_closed_returns_none():
    bug = make_unreadable_bug(701)
    fallback = [make_lp_task("linux-raspi (Ubuntu)", "Fix Released", True)]

    assert extract_bug_record(bug, {"linux-raspi"}, fallback_tasks=fallback) is None


def test_extract_bug_record_raises_without_fallback():
    bug = make_unreadable_bug(702)
    with pytest.raises(Exception, match="401"):
        extract_bug_record(bug, {"linux-raspi"})


def test_build_fallback_task_records_dedupes_and_later_wins():
    stored = TaskRecord(
        target="linux-raspi (Ubuntu)", target_display="linux-raspi (Ubuntu)", status="New", is_complete=False
    )
    fresh = make_lp_task("linux-raspi (Ubuntu)", "Triaged", False)
    upstream = make_lp_task("linux", "New", False)
    upstream.web_link = "https://bugs.launchpad.net/linux/+bug/1"

    records = build_fallback_task_records([stored, fresh, upstream])

    assert len(records) == 1
    assert records[0].status == "Triaged"


def test_scan_full_keeps_bug_with_unreadable_task_list():
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    bug = make_unreadable_bug(710)
    search_task = make_lp_task("linux-raspi (Ubuntu)", "Deferred", False)
    search_task.bug = bug
    sp_mock.searchTasks.return_value = [search_task]

    results = scan_full(ubuntu=ubuntu_mock, packages=["linux-raspi"], series_list=[])

    assert "710" in results
    assert [t["status"] for t in results["710"]["tasks"]] == ["Deferred"]


def test_scan_full_skips_failing_bug_and_keeps_others():
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    broken_bug = make_unreadable_bug(720)
    broken_task = MagicMock()
    broken_task.bug = broken_bug
    # Fallback task conversion fails too
    broken_task.bug_target_name = "linux-raspi (Ubuntu)"
    type(broken_task).status = PropertyMock(side_effect=RuntimeError("boom"))

    good_bug = make_unreadable_bug(721)
    good_bug.bug_tasks = [make_lp_task("linux-raspi (Ubuntu)", "New", False)]
    good_task = MagicMock()
    good_task.bug = good_bug

    sp_mock.searchTasks.return_value = [broken_task, good_task]

    results = scan_full(ubuntu=ubuntu_mock, packages=["linux-raspi"], series_list=[])

    assert "720" not in results
    assert "721" in results


def test_scan_incremental_merges_stored_and_fresh_tasks_when_task_list_unreadable():
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    series_mock = MagicMock()
    series_mock.getSourcePackage.return_value = None
    ubuntu_mock.getSeries.return_value = series_mock

    existing_bugs = {
        "730": {
            "id": 730,
            "title": "CVE-2026-730",
            "package": "linux-raspi",
            "packages": ["linux-raspi"],
            "tasks": [
                {"target": "linux-raspi (Ubuntu)", "status": "New", "is_complete": False},
                {"target": "linux-raspi (Ubuntu Noble)", "status": "Confirmed", "is_complete": False},
            ],
        }
    }

    bug = make_unreadable_bug(730)
    # Only the distro task was modified, and it got fixed; the Noble task is still open
    fresh_task = make_lp_task("linux-raspi (Ubuntu)", "Fix Released", True)
    fresh_task.bug = bug
    sp_mock.searchTasks.return_value = [fresh_task]

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-raspi"],
        series_list=["noble"],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    assert "730" in updated
    tasks = {t["target"]: t["status"] for t in updated["730"]["tasks"]}
    assert tasks == {"linux-raspi (Ubuntu)": "Fix Released", "linux-raspi (Ubuntu Noble)": "Confirmed"}


def test_scan_incremental_keeps_previous_state_when_extraction_fails():
    ubuntu_mock = MagicMock()
    sp_mock = MagicMock()
    ubuntu_mock.getSourcePackage.return_value = sp_mock
    ubuntu_mock.getSeries.return_value = None

    existing_bugs = {
        "740": {
            "id": 740,
            "title": "Existing",
            "package": "linux-raspi",
            "tasks": [{"target": "linux-raspi (Ubuntu)", "status": "New", "is_complete": False}],
        }
    }

    bug = MagicMock()
    bug.id = 740
    type(bug).duplicate_of_link = PropertyMock(side_effect=RuntimeError("boom"))
    modified_task = MagicMock()
    modified_task.bug = bug
    sp_mock.searchTasks.return_value = [modified_task]

    updated = scan_incremental(
        ubuntu=ubuntu_mock,
        packages=["linux-raspi"],
        series_list=[],
        existing_bugs=existing_bugs,
        since_utc=datetime.now(UTC),
    )

    assert updated["740"] == existing_bugs["740"]


def test_incremental_statuses_include_deferred():
    assert "Deferred" in ALL_LAUNCHPAD_STATUSES
